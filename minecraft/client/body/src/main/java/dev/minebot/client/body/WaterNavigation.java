package dev.minebot.client.body;

import baritone.api.pathing.goals.Goal;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.PriorityQueue;
import java.util.concurrent.CancellationException;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.tags.FluidTags;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.BubbleColumnBlock;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

/** A route movement over observed water and its standable banks. */
final class WaterNavigation {
    // Conservative travel estimates in blocks/tick. The mover measures air and position again on each tick.
    private static final double FLOAT_SPEED = 0.095;
    private static final double SPRINT_SPEED = 0.16;
    private static final double RISE_SPEED = 0.09;
    // In a still open column the swimmer can sprint straight down and jump straight up.
    // Measured both strokes and remaining air in diveOpenWater. Other routes use travel().
    private static final double OPEN_DESCENT = 0.20;
    private static final double OPEN_ASCENT = 0.15;
    private static final double FLOW_PUSH = 0.014;
    private static final double LAVA_EDGE_COST = 200.0;
    static final double AIR_MARGIN = 20; // Time to turn and clear the last submerged cell.
    private static final double AIR_REFILL_PER_TICK = 4;
    private static final int SEARCH_CELLS = 4096;
    // The surface of an open sea is two-dimensional. Let an actual shore
    // request reach farther across it without expanding dives or the periodic
    // nearest-exit sample (which can run on the client thread).
    private static final int SHORE_SURFACE_CELLS = 8 * SEARCH_CELLS;
    // Execution bound: water cells one plan's way-up table may gather. Below
    // it the table is exact. Past it a cell the table has not reached has no
    // way up, and a reached one is priced by the ways inside the table: a way
    // that is there, if maybe not the cheapest.
    private static final int ASCENT_REGION_CELLS = 8 * SEARCH_CELLS;
    // Execution bound: travel ticks around the seeds the way-up table first
    // gathers; it grows by doubling as the search asks about farther cells.
    private static final double ASCENT_FIRST_REACH = 64;
    private static final int STALL_TICKS = 40;
    private static final List<Direction> HORIZONTAL = List.of(Direction.NORTH, Direction.SOUTH, Direction.WEST, Direction.EAST);

    /** Convert the sampled cell count to a conservative time-to-air fact. */
    static double wayUpSeconds(int blocks) {
        return Math.max(0, blocks) / (RISE_SPEED * 20.0);
    }

    static boolean returnDue(int air, int remaining) {
        return remaining > 0 && air <= wayUpSeconds(remaining) * 20 + AIR_MARGIN;
    }

    static double lavaEdgePenalty(boolean adjacent) {
        return adjacent ? LAVA_EDGE_COST : 0.0;
    }

    static boolean diveFits(double spent, double ascent, double available) {
        return Double.isFinite(ascent) && spent + ascent < available;
    }

    enum Mode { FLOAT, DIVE, BANK }
    enum Step { MOVING, LANDED, ARRIVED, NO_ROUTE, LOW_AIR }
    record Cell(BlockPos pos, Vec3 aim, Mode mode) {
        boolean air() { return mode != Mode.DIVE; }
    }
    private record Node(Cell cell, Node from, double cost, double withoutAir, double airBudget) implements Comparable<Node> {
        @Override public int compareTo(Node other) { return Double.compare(cost, other.cost); }
    }
    private record Route(List<Cell> cells, boolean forAir, double cost, double returnToAir, boolean openDive) {}
    private record Current(Vec3 velocity, double bubble) {}
    /** The Body as a plan starts from, read on the client thread when the plan is asked for. */
    private record From(long tick, Vec3 position, BlockPos feet, int air, int maxAir, boolean canSprint) {
        static From of(Minecraft client) {
            return new From(client.level.getGameTime(), client.player.position(), client.player.blockPosition(),
                client.player.getAirSupply(), client.player.getMaxAirSupply(), canDiveFast(client));
        }
    }
    enum Plan { ROUTE, NONE, PENDING }
    // What a plan still being worked out was asked for: a route, a way to air
    // before the next submerged leg, or the way on after a breath.
    private enum Ask { PLAN, AIR, BREATH }
    private record Answer(Route route, boolean airStop) {}

    // Plans run on their own thread, as the exposure walks do, so the client
    // thread and the instincts on it keep ticking through a large plan. One
    // thread: the way-up table it keeps is read by it alone.
    private static final ExecutorService PLANNER = Executors.newSingleThreadExecutor(runnable -> {
        Thread thread = new Thread(runnable, "minebot-water-plan");
        thread.setDaemon(true);
        thread.setPriority(Thread.NORM_PRIORITY - 1);
        return thread;
    });
    // Execution bound: wall time one client tick waits for a plan it asked
    // for. A plan done within it is taken that tick; a longer one is taken on
    // the tick it is done, the mover holding no key down meanwhile.
    private static final long PLAN_WAIT_MS = 20;
    private static Future<Answer> latestPlan;
    private Future<Answer> pending;
    private Ask asked;

    private final Goal goal;
    private final int maxWaterDrop;
    // Whether a route may leave the water onto a bank: a walk to a land goal and
    // go_ashore do; surfacing, a swim to a water cell and a dive never do.
    private final boolean banks;
    private final boolean shoreOnly;
    // Air ticks kept back on every submerged leg: the time to turn and clear the
    // last submerged cell, or the reserve a dive is asked to keep.
    private final double airMargin;
    private Route route;
    private final BlockPos surfaceDestination;
    private BlockPos submergedDestination;
    private boolean crossing;
    private boolean stayAtAir;
    private BlockPos entering;
    private int next;
    private int stalledTicks;
    private double bestGap = Double.POSITIVE_INFINITY;
    private boolean refill;
    private boolean entered;
    private int floatTicks;
    private int sprintTicks;
    private int submergedTicks;
    private int flowTicks;
    private int bubbleTicks;
    /** Water cells where the mover made no physical progress; avoid replanning into the same trap. */
    // A stall describes an approach, not a permanent change to the world.
    private final Set<BlockPos> blockedCells = new HashSet<>();
    private Cell lastStall;
    private int airStops;

    WaterNavigation(Goal goal, int maxWaterDrop, boolean banks, double airMargin) {
        this(goal, maxWaterDrop, banks, airMargin, null, false);
    }

    WaterNavigation(Goal goal, int maxWaterDrop, boolean banks, double airMargin, BlockPos surfaceDestination) {
        this(goal, maxWaterDrop, banks, airMargin, surfaceDestination, false);
    }

    static WaterNavigation submerged(Goal goal, int maxWaterDrop, double airMargin, BlockPos target) {
        WaterNavigation mover = new WaterNavigation(goal, maxWaterDrop, false, airMargin);
        mover.submergedDestination = target;
        return mover;
    }

    static WaterNavigation ashore(Goal goal) {
        return new WaterNavigation(goal, goal == null ? 0 : 1, true, AIR_MARGIN, null, true);
    }

    /** Leave a breathing pocket only across connected water with air overhead. */
    static WaterNavigation fromAirPocket() {
        WaterNavigation mover = ashore(null);
        mover.stayAtAir = true;
        return mover;
    }

    private WaterNavigation(Goal goal, int maxWaterDrop, boolean banks, double airMargin,
                           BlockPos surfaceDestination, boolean shoreOnly) {
        this.surfaceDestination = surfaceDestination;
        this.shoreOnly = shoreOnly;
        this.goal = goal;
        this.maxWaterDrop = maxWaterDrop;
        this.banks = banks;
        this.airMargin = airMargin;
    }

    static boolean water(Minecraft client, BlockPos pos) {
        return Hazards.loaded(client.level, pos) && client.level.getFluidState(pos).is(FluidTags.WATER)
            && client.level.getBlockState(pos).getCollisionShape(client.level, pos).isEmpty();
    }

    /**
     * In water too deep to wade: the eyes under, or water under the feet
     * cell too. A Body wading a flow on the ground walks, as Baritone moves
     * it; a Body jumping out of a shallow pour is not swimming either.
     */
    static boolean swimming(Minecraft client) {
        BlockPos feet = client.player.blockPosition();
        return client.player.isInWater() && (client.player.isEyeInFluid(FluidTags.WATER) || water(client, feet.below()));
    }

    static boolean canLeaveBank(boolean grounded, boolean pathEntersWater, boolean routeFound) {
        return grounded && (pathEntersWater || !routeFound);
    }

    static boolean allowBankDetour(boolean inWater, boolean banks, boolean shoreOnly, boolean directed) {
        return inWater && banks && !shoreOnly && directed;
    }

    static boolean nearWater(Minecraft client) {
        BlockPos feet = client.player.blockPosition();
        if (client.player.isInWater() || water(client, feet)) return true;
        for (Direction side : HORIZONTAL) {
            BlockPos beside = feet.relative(side);
            if (water(client, beside) || water(client, beside.below())) return true;
        }
        return false;
    }

    /** A wet cell touching lava is a costly edge, so an open route wins it. */
    static boolean lavaAdjacent(Minecraft client, BlockPos pos) {
        return Hazards.hurtingFluidAt(client.level, pos, true);
    }

    /** The bank, the entry step and its next cell need the same exposed surface. */
    private static boolean openSurface(Minecraft client, Cell cell) {
        return cell != null && cell.mode() == Mode.FLOAT && !lavaAdjacent(client, cell.pos());
    }

    /** An observable surface only, not a promise of a safe fall or a route. */
    static boolean exposedWater(Minecraft client, BlockPos pos) {
        return openSurface(client, wetCell(client, pos));
    }

    private static Vec3 flow(Minecraft client, BlockPos pos) {
        if (!water(client, pos)) return Vec3.ZERO;
        var state = client.level.getBlockState(pos);
        if (state.is(Blocks.BUBBLE_COLUMN)) {
            return new Vec3(0, state.getValue(BubbleColumnBlock.DRAG_DOWN) ? -1 : 1, 0);
        }
        return state.getFluidState().getFlow(client.level, pos);
    }

    private static Current current(Minecraft client) {
        // Use the fluid cells the hull overlaps, including the second cell during a crossing.
        AABB box = client.player.getBoundingBox().deflate(0.001);
        Vec3 sum = Vec3.ZERO;
        double bubble = 0;
        int samples = 0;
        for (BlockPos pos : BlockPos.betweenClosed(BlockPos.containing(box.minX, box.minY, box.minZ),
                BlockPos.containing(box.maxX, box.maxY, box.maxZ))) {
            if (water(client, pos) && surface(client, pos) > box.minY) {
                Vec3 drift = flow(client, pos);
                sum = sum.add(drift);
                if (client.level.getBlockState(pos).is(Blocks.BUBBLE_COLUMN)) bubble += drift.y;
                samples++;
            }
        }
        return new Current(samples == 0 ? Vec3.ZERO : sum.scale(1.0 / samples), bubble);
    }

    /** Follow one cell of the observed current. A wall or a water landing stops a fall. */
    private static boolean flowHazard(Minecraft client, Vec3 flow) {
        if (flow.lengthSqr() < 1.0e-6) return false;
        Vec3 step = flow.normalize().scale(0.25);
        Level level = client.level;
        BlockPos origin = client.player.blockPosition();
        for (int i = 1; i <= 5; i++) {
            Vec3 point = client.player.position().add(step.scale(i));
            BlockPos next = BlockPos.containing(point);
            if (next.equals(origin)) continue;
            if (!Hazards.loaded(level, next)) return false;
            if (Hazards.hurtingFluid(level.getFluidState(next))) return true;
            if (!level.getBlockState(next).getCollisionShape(level, next).isEmpty()) return false;
            if (level.getFluidState(next).isEmpty()
                    && Hazards.lethalBelow(level, next, client.player.getHealth())) return true;
        }
        return false;
    }

    private static double surface(Minecraft client, BlockPos pos) {
        return pos.getY() + client.level.getFluidState(pos).getHeight(client.level, pos);
    }

    private static boolean clear(Minecraft client, Vec3 feet, double height) {
        double half = client.player.getBbWidth() / 2.0 - 0.001;
        AABB box = new AABB(feet.x - half, feet.y, feet.z - half, feet.x + half, feet.y + height, feet.z + half);
        if (box.minY < client.level.getMinY() || box.maxY >= client.level.getMaxY()) return false;
        for (BlockPos pos : BlockPos.betweenClosed(BlockPos.containing(box.minX, box.minY, box.minZ),
                BlockPos.containing(box.maxX, box.maxY, box.maxZ))) {
            if (!Hazards.loaded(client.level, pos) || Hazards.inside(client.level.getBlockState(pos)) != null) return false;
        }
        return !client.level.getBlockCollisions(client.player, box).iterator().hasNext();
    }

    private static Cell wetCell(Minecraft client, BlockPos pos) {
        if (!water(client, pos)) return null;
        double top = surface(client, pos);
        Vec3 at = Vec3.atBottomCenterOf(pos);
        Vec3 afloat = at.add(0, Math.max(0, top - pos.getY() - 0.22), 0);
        // A floating player rises above the feet cell.  Check the full body
        // at that raised position (including the block two cells above the
        // feet); a Baritone foot-only route can otherwise select leaves or a
        // low ceiling that the actual swimmer cannot cross.
        if (!water(client, pos.above()) && clear(client, afloat, 1.9)) return new Cell(pos, afloat, Mode.FLOAT);
        Vec3 submerged = at.add(0, 0.20, 0);
        return clear(client, submerged, 0.6) ? new Cell(pos, submerged, Mode.DIVE) : null;
    }

    static boolean dryGround(Minecraft client) {
        return client.player.onGround() && !client.player.isInWater() && !Hazards.inHurtingFluid(client.player)
            && bank(client, client.player.blockPosition()) != null;
    }

    private static Cell bank(Minecraft client, BlockPos pos) {
        Vec3 at = Vec3.atBottomCenterOf(pos);
        if (!clear(client, at, 1.8) || !client.level.getFluidState(pos).isEmpty()
            || !client.level.getFluidState(pos.above()).isEmpty() || !client.level.getFluidState(pos.below()).isEmpty()
            || !client.level.getBlockState(pos.below()).isFaceSturdy(client.level, pos.below(), Direction.UP)) return null;
        return new Cell(pos, at, Mode.BANK);
    }

    private List<Cell> seeds(Minecraft client) {
        BlockPos feet = client.player.blockPosition();
        Cell wet = wetCell(client, feet);
        if (wet == null && client.player.isInWater()) wet = wetCell(client, feet.below());
        if (wet != null) return List.of(wet);
        if (!client.player.onGround()) return List.of();
        List<Cell> cells = new ArrayList<>();
        for (Direction direction : HORIZONTAL) {
            BlockPos beside = feet.relative(direction);
            // wetCell accepts a swimmer's 0.6-high pose. From a dry bank
            // the first step must fit the walker before a dive is possible.
            Cell entry = wetCell(client, beside);
            if (entry == null && maxWaterDrop >= 1) entry = wetCell(client, beside.below());
            if (entry == null || !clear(client, Vec3.atBottomCenterOf(beside), 1.8)) continue;
            if ((shoreOnly || !banks && maxWaterDrop > 0) && !openSurface(client, entry)) continue;
            cells.add(entry);
        }
        return cells;
    }

    private void neighbors(Minecraft client, Cell from, Map<BlockPos, Cell> seen, List<Cell> cells) {
        neighbors(client, from, seen, cells, banks);
    }

    private static void neighbors(Minecraft client, Cell from, Map<BlockPos, Cell> seen, List<Cell> cells, boolean banks) {
        for (Direction side : HORIZONTAL) {
            BlockPos beside = from.pos().relative(side);
            add(cells, wet(client, beside, seen));
            // Flow may step down into a lower exposed water surface.
            Cell down = wet(client, beside.below(), seen);
            if (from.air() && down != null && down.air() && clear(client, Vec3.atBottomCenterOf(beside), 1.8)) add(cells, down);
            if (banks && from.air()) {
                add(cells, bank(client, beside));
                // The exit step ends with feet at the bank's level. A low
                // ceiling can cap the jump while leaving full standing room.
                if (clear(client, Vec3.atBottomCenterOf(from.pos().above()), 1.8)) add(cells, bank(client, beside.above()));
            }
        }
        add(cells, wet(client, from.pos().above(), seen));
        add(cells, wet(client, from.pos().below(), seen));
    }

    private static void add(List<Cell> cells, Cell cell) {
        if (cell != null) cells.add(cell);
    }

    private static Cell wet(Minecraft client, BlockPos pos, Map<BlockPos, Cell> seen) {
        if (!seen.containsKey(pos)) seen.put(pos, wetCell(client, pos));
        return seen.get(pos);
    }

    private static double travel(Minecraft client, Vec3 from, Cell to) {
        Vec3 delta = to.aim().subtract(from);
        Vec3 flow = flow(client, to.pos());
        double speed = to.mode() == Mode.DIVE ? SPRINT_SPEED : FLOAT_SPEED;
        double horizontal = delta.horizontalDistance();
        double along = horizontal == 0 ? 0 : (delta.x * flow.x + delta.z * flow.z) / horizontal;
        // The vanilla current is acceleration. Estimate terminal drift under water drag.
        double flatTicks = horizontal / Math.max(speed / 3, speed + along * FLOW_PUSH / (to.mode() == Mode.DIVE ? 0.1 : 0.2));
        double verticalSpeed = RISE_SPEED;
        if (client.level.getBlockState(to.pos()).is(Blocks.BUBBLE_COLUMN)) {
            verticalSpeed *= flow.y * delta.y >= 0 ? 2.0 : 0.5;
        }
        return Math.max(flatTicks, Math.abs(delta.y) / verticalSpeed);
    }

    /**
     * Ticks from this cell up to air, or infinity when no way up fits in a full
     * bar of air: the travel ticks of the cheapest way through water cells to
     * the first cell with air, read from this game tick's way-up table.
     */
    private static double ascentFrom(Minecraft client, From from, Set<BlockPos> blocked, Cell cell, List<Cell> seeds) {
        if (blocked.contains(cell.pos())) return Double.POSITIVE_INFINITY;
        return Ascent.of(client, from, seeds, blocked).ticksUp(client, cell);
    }

    /**
     * The way up to air from every water cell around the search's seeds, priced
     * by one search outward from the cells with air (a reverse Dijkstra), so a
     * plan pays for each cell once instead of one upward search per cell.
     *
     * The table covers the cells within a travel reach of the seeds (a forward
     * Dijkstra over the same moves and costs). A cell's price is exact once
     * the reach covers its own distance plus the price asked about: every
     * cheaper way up from it then lies inside the table, since a way's cells
     * are no farther from the seeds than the cell plus the way's cost. When a
     * query is not yet covered the reach doubles (at least to what the query
     * needs) and the table is priced again, so the total work stays linear in
     * the cells gathered. The table serves one plan: the searches of a plan
     * asked for from the same Body, seeds and blocked cells share it. Built
     * and read on the planner's thread only.
     */
    private static final class Ascent {
        private record Reach(Cell cell, double cost) implements Comparable<Reach> {
            @Override public int compareTo(Reach other) { return Double.compare(cost, other.cost); }
        }
        private record Up(BlockPos pos, double cost, double ticks) implements Comparable<Up> {
            @Override public int compareTo(Up other) { return Double.compare(cost, other.cost); }
        }
        private static final Direction[] AROUND = Direction.values();
        // The tick's table; one thread plans, so one slot serves.
        private static Ascent last;

        private final Level level;
        private final From from;
        private final List<Cell> seeds;
        private final Set<BlockPos> blocked;
        private final double ceiling;
        private final HashMap<BlockPos, Cell> seen = new HashMap<>();
        private final HashMap<BlockPos, Double> lava = new HashMap<>();
        private final HashMap<BlockPos, Double> reached = new HashMap<>();
        private final PriorityQueue<Reach> frontier = new PriorityQueue<>();
        private final HashMap<BlockPos, double[]> up = new HashMap<>();
        private double reach;
        private boolean full;

        private Ascent(Minecraft client, From from, List<Cell> seeds, Set<BlockPos> blocked) {
            this.level = client.level;
            this.from = from;
            this.seeds = List.copyOf(seeds);
            this.blocked = Set.copyOf(blocked);
            this.ceiling = from.maxAir() + LAVA_EDGE_COST;
            for (Cell seed : seeds) {
                if (blocked.contains(seed.pos())) continue;
                seen.put(seed.pos(), seed);
                frontier.add(new Reach(seed, 0));
            }
        }

        static Ascent of(Minecraft client, From from, List<Cell> seeds, Set<BlockPos> blocked) {
            Ascent table = last;
            if (table == null || table.level != client.level || !table.from.equals(from)
                    || !table.seeds.equals(seeds) || !table.blocked.equals(blocked)) {
                table = new Ascent(client, from, seeds, blocked);
                last = table;
            }
            return table;
        }

        double ticksUp(Minecraft client, Cell cell) {
            BlockPos pos = cell.pos();
            if (reach == 0) grow(client, ASCENT_FIRST_REACH);
            while (!reached.containsKey(pos) && !full && !frontier.isEmpty()) grow(client, 2 * reach);
            Double distance = reached.get(pos);
            if (distance == null) return Double.POSITIVE_INFINITY;
            // As the single upward search priced it: the way up must fit the
            // ceiling with the move into this cell counted.
            double allowed = ceiling - travel(client, from.position(), cell) - lava(client, pos);
            if (allowed < 0) return Double.POSITIVE_INFINITY;
            double[] known = up.get(pos);
            double cost = known == null ? Double.POSITIVE_INFINITY : known[0];
            double needed = distance + Math.min(cost, allowed);
            if (needed > reach && !full && !frontier.isEmpty()) {
                grow(client, Math.max(needed, 2 * reach));
                known = up.get(pos);
                cost = known == null ? Double.POSITIVE_INFINITY : known[0];
            }
            return cost <= allowed ? known[1] : Double.POSITIVE_INFINITY;
        }

        /** A plan given up part way leaves no half-priced table behind. */
        private void stopWhenCancelled() {
            if (!Thread.currentThread().isInterrupted()) return;
            last = null;
            throw new CancellationException();
        }

        private double lava(Minecraft client, BlockPos pos) {
            return lava.computeIfAbsent(pos, at -> lavaEdgePenalty(lavaAdjacent(client, at)));
        }

        /** Gather every cell within this travel reach of the seeds, then price the way up of all of them. */
        private void grow(Minecraft client, double to) {
            reach = to;
            List<Cell> adjacent = new ArrayList<>(10);
            while (!frontier.isEmpty() && frontier.peek().cost() <= reach) {
                stopWhenCancelled();
                if (reached.size() >= ASCENT_REGION_CELLS) {
                    full = true;
                    break;
                }
                Reach at = frontier.remove();
                Cell cell = at.cell();
                if (reached.containsKey(cell.pos())) continue;
                reached.put(cell.pos(), at.cost());
                adjacent.clear();
                neighbors(client, cell, seen, adjacent, false);
                for (Cell other : adjacent) {
                    if (blocked.contains(other.pos()) || reached.containsKey(other.pos())) continue;
                    frontier.add(new Reach(other, at.cost() + travel(client, cell.aim(), other) + lava(client, other.pos())));
                }
            }
            price(client);
        }

        /** One search from the gathered cells with air down through the gathered water cells. */
        private void price(Minecraft client) {
            up.clear();
            var queue = new PriorityQueue<Up>();
            for (BlockPos pos : reached.keySet()) {
                Cell cell = seen.get(pos);
                if (cell != null && cell.air()) {
                    up.put(pos, new double[] {0, 0});
                    queue.add(new Up(pos, 0, 0));
                }
            }
            while (!queue.isEmpty()) {
                stopWhenCancelled();
                Up at = queue.remove();
                if (at.cost() > ceiling) break;
                double[] best = up.get(at.pos());
                if (best == null || at.cost() > best[0]) continue;
                Cell to = seen.get(at.pos());
                double toLava = lava(client, at.pos());
                for (Direction side : AROUND) {
                    BlockPos from = at.pos().relative(side);
                    if (!reached.containsKey(from)) continue;
                    Cell cell = seen.get(from);
                    if (cell == null || cell.mode() != Mode.DIVE) continue;
                    double move = travel(client, cell.aim(), to);
                    double cost = at.cost() + move + toLava;
                    double[] earlier = up.get(from);
                    if (earlier != null && earlier[0] <= cost) continue;
                    up.put(from, new double[] {cost, at.ticks() + move});
                    queue.add(new Up(from, cost, at.ticks() + move));
                }
            }
        }
    }

    private Route search(Minecraft client, From from, Set<BlockPos> blocked, List<Cell> seeds,
                         boolean surfaceOnly, boolean forAir, boolean forExit) {
        if (seeds.isEmpty()) return null;
        var queue = new PriorityQueue<Node>();
        var visited = new HashMap<BlockPos, Node>();
        var seen = new HashMap<BlockPos, Cell>();
        double air = from.air() - airMargin;
        double fullAir = from.maxAir() - airMargin;
        for (Cell seed : seeds) {
            if (blocked.contains(seed.pos())) continue;
            if (surfaceOnly && !seed.air()) continue;
            double elapsed = travel(client, from.position(), seed);
            double cost = elapsed + lavaEdgePenalty(lavaAdjacent(client, seed.pos()));
            queue.add(new Node(seed, null, cost, seed.air() ? 0 : elapsed, seed.air() ? fullAir : air));
        }
        Node exit = null;
        double exitScore = Double.POSITIVE_INFINITY;
        double startScore = heuristic(from.feet());
        int expanded = 0;
        int limit = (shoreOnly || forExit) && surfaceOnly ? SHORE_SURFACE_CELLS : SEARCH_CELLS;
        while (!queue.isEmpty() && expanded < limit) {
            if (Thread.currentThread().isInterrupted()) throw new CancellationException();
            Node at = queue.remove();
            Cell cell = at.cell();
            if (blocked.contains(cell.pos())) continue;
            Node earlier = visited.get(cell.pos());
            if (earlier != null && (cell.air() || earlier.airBudget() - earlier.withoutAir() >= at.airBudget() - at.withoutAir())) continue;
            if (!forAir && at.withoutAir() >= at.airBudget() && !cell.air()) continue;
            visited.put(cell.pos(), at);
            expanded++;
            if (surfaceOnly && submergedDestination != null && from.canSprint() && cell.mode() == Mode.FLOAT
                    && cell.pos().getX() == submergedDestination.getX() && cell.pos().getZ() == submergedDestination.getZ()) {
                Route down = openDive(client, at, blocked);
                if (down != null) return down;
            }
            if (!forExit && forAir && cell.air()) return route(at, true, 0);
            if (!forExit && !forAir && inGoal(cell)) {
                double reserve = cell.air() ? 0 : ascentFrom(client, from, blocked, cell, seeds);
                if (cell.air() || diveFits(at.withoutAir(), reserve, at.airBudget())) return route(at, false, reserve);
            }
            if (cell.mode() == Mode.BANK) {
                double score = heuristic(cell.pos()) + at.cost();
                if (forExit) return route(at, false, 0);
                if (shoreOnly) continue; // A nearer bank outside the requested radius is not the goal.
                if (heuristic(cell.pos()) < startScore && score < exitScore) {
                    exit = at;
                    exitScore = score;
                }
                continue;
            }
            List<Cell> adjacent = new ArrayList<>(10);
            neighbors(client, cell, seen, adjacent);
            for (Cell other : adjacent) {
                if (surfaceOnly && !other.air()) continue;
                double ticks = travel(client, cell.aim(), other);
                double airSpent = at.withoutAir() + ticks;
                if (!forAir && !other.air()) {
                    if (!diveFits(airSpent, ascentFrom(client, from, blocked, other, seeds), at.airBudget())) continue;
                }
                // Air refills at the surface. Account for refill and for building
                // horizontal momentum when entering the sprint pose under water drag.
                double cost = ticks + lavaEdgePenalty(lavaAdjacent(client, other.pos()));
                if (!forAir && (!cell.air() || !other.air())) cost += ticks / AIR_REFILL_PER_TICK;
                if (!forAir && cell.air() && !other.air()) cost += 1 / 0.1;
                queue.add(new Node(other, at, at.cost() + cost, other.air() ? 0 : airSpent,
                    other.air() ? fullAir : at.airBudget()));
            }
        }
        return exit == null ? null : route(exit, false, 0);
    }

    private boolean inGoal(Cell cell) {
        return goal != null && (!shoreOnly || cell.mode() == Mode.BANK) && goal.isInGoal(cell.pos());
    }

    private double heuristic(BlockPos pos) {
        return goal == null ? 0 : goal.heuristic(pos.getX(), pos.getY(), pos.getZ());
    }

    private static Route route(Node end, boolean forAir, double returnToAir) {
        List<Cell> cells = new ArrayList<>();
        for (Node at = end; at != null; at = at.from()) cells.add(at.cell());
        Collections.reverse(cells);
        return new Route(cells, forAir, end.cost(), returnToAir, false);
    }

    private static boolean canDiveFast(Minecraft client) {
        return client.player.getFoodData().getFoodLevel() > 6 && !client.player.isUsingItem();
    }

    private static boolean stillWater(Minecraft client, BlockPos pos) {
        return client.level.getBlockState(pos).is(Blocks.WATER) && client.level.getFluidState(pos).isSource()
            && flow(client, pos).lengthSqr() == 0 && !lavaAdjacent(client, pos);
    }

    /** Use the surface route to the target column. Verify the whole way down and the same way back.
     * A roof, moving water, a missing cell or a blocked turn leaves it to the ordinary 3D search. */
    private Route openDive(Minecraft client, Node surface, Set<BlockPos> blocked) {
        BlockPos top = surface.cell().pos();
        if (!stillWater(client, top)) return null;
        List<Cell> cells = new ArrayList<>(route(surface, false, 0).cells());
        for (BlockPos pos = top.below(); pos.getY() >= submergedDestination.getY(); pos = pos.below()) {
            if (blocked.contains(pos) || !stillWater(client, pos)) return null;
            Cell cell = wetCell(client, pos);
            if (cell == null || cell.mode() != Mode.DIVE) return null;
            double depth = surface.cell().aim().y - cell.aim().y;
            double down = depth / OPEN_DESCENT, up = depth / OPEN_ASCENT;
            if (!diveFits(down, up, surface.airBudget())) return null;
            cells.add(cell);
            if (inGoal(cell)) return new Route(cells, false, surface.cost() + down, up, true);
        }
        return null;
    }

    /** Advance along the requested bearing only over observed, connected open
     * water. Verify the entire swept player footprint through the next cell,
     * including both sides of a diagonal. The destination need not be loaded.
     * At an obstacle the local planner owns the detour and the final approach. */
    private Cell surfaceStep(Minecraft client) {
        if (surfaceDestination == null) return null;
        BlockPos feet = client.player.blockPosition();
        // Close the gap from a bank before applying the all-water footprint
        // test. The requested destination may be beyond the local route search.
        if (entering != null) {
            Cell entry = wetCell(client, entering);
            if (openSurface(client, entry) && !reached(client, entry, true)) return entry;
            entering = null;
        }
        if (!client.player.isInWater() && client.player.onGround()) {
            double best = feet.distSqr(surfaceDestination);
            for (Cell entry : seeds(client)) {
                if (entry.mode() != Mode.FLOAT || blockedCells.contains(entry.pos())) continue;
                double gap = entry.pos().distSqr(surfaceDestination);
                if (gap >= best) continue;
                // Do not shortcut into an isolated puddle. Leave detours to
                // the route planner when the bearing has no onward water.
                for (Direction side : HORIZONTAL) {
                    BlockPos ahead = entry.pos().relative(side);
                    if (ahead.distSqr(surfaceDestination) >= gap) continue;
                    Cell next = wetCell(client, ahead);
                    if (!openSurface(client, next)) continue;
                    entering = entry.pos();
                    best = gap;
                    break;
                }
            }
            return entering == null ? null : wetCell(client, entering);
        }
        // Buoyancy can lift the whole hull above the water between ticks.
        // Continue over the same open surface until landing, including at the crest.
        if (!client.player.isInWater() && (!crossing || client.player.onGround())) return null;
        Cell here = wetCell(client, feet);
        if (here == null) here = wetCell(client, feet.below());
        // The feet drop one cell as the eyes dip to enter the swimming pose.
        if (here != null && here.mode() == Mode.DIVE) here = wetCell(client, feet.above());
        if (here == null || here.mode() != Mode.FLOAT) return null;
        Vec3 from = client.player.position();
        Vec3 delta = Vec3.atBottomCenterOf(surfaceDestination).subtract(from).multiply(1, 0, 1);
        if (delta.horizontalDistance() <= 1 && client.player.isInWater()) return null;
        Vec3 step = delta.horizontalDistance() <= 1 ? delta : delta.normalize();
        double half = client.player.getBbWidth() / 2.0;
        int y = here.pos().getY();
        BlockPos low = BlockPos.containing(from.x - half + Math.min(0, step.x), y, from.z - half + Math.min(0, step.z));
        BlockPos high = BlockPos.containing(from.x + half + Math.max(0, step.x), y, from.z + half + Math.max(0, step.z));
        for (BlockPos p : BlockPos.betweenClosed(low, high)) {
            Cell cell = wetCell(client, p);
            if (cell == null || cell.mode() != Mode.FLOAT) return null;
        }
        Vec3 aim = new Vec3(from.x + step.x, here.aim().y, from.z + step.z);
        return new Cell(BlockPos.containing(aim), aim, Mode.FLOAT);
    }

    /**
     * Plan the route from where the Body is: ROUTE when one is found, NONE
     * when none is, PENDING while the planner's thread still works on it.
     * Called again while PENDING, it waits for that same plan.
     */
    Plan plan(Minecraft client) {
        return plan(client, Ask.PLAN);
    }

    /** Whether a plan asked for is still being worked out. */
    boolean planning() {
        return pending != null;
    }

    private Plan plan(Minecraft client, Ask ask) {
        if (pending == null) {
            if (client.level.dimension().equals(Level.NETHER) || Hazards.inHurtingFluid(client.player)) return Plan.NONE;
            crossing = surfaceStep(client) != null;
            if (crossing) {
                resetWaypoint();
                return Plan.ROUTE;
            }
            submit(client, ask, true);
        }
        return settle(client);
    }

    /**
     * Hand a plan to the planner's thread with what it reads of the Body taken
     * now: where it is, its air, its seeds and the cells it gave up on.
     */
    private void submit(Minecraft client, Ask ask, boolean whole) {
        From from = From.of(client);
        Set<BlockPos> blocked = Set.copyOf(blockedCells);
        List<Cell> seeds = seeds(client);
        boolean inWater = client.player.isInWater();
        // One Body follows one plan: a newer one makes an older one moot.
        if (latestPlan != null) latestPlan.cancel(true);
        // After a full refill another trip to the same air cell cannot
        // make the bank or destination reachable.
        boolean allowAirStop = inWater && ask != Ask.BREATH;
        pending = PLANNER.submit(() -> whole ? routeFrom(client, from, blocked, seeds, allowAirStop)
            : answer(search(client, from, blocked, seeds, false, true, false), true));
        latestPlan = pending;
        asked = ask;
    }

    private static Answer answer(Route route, boolean forAir) {
        return new Answer(route, forAir && route != null);
    }

    /** The route a plan takes; on the planner's thread. */
    private Answer routeFrom(Minecraft client, From from, Set<BlockPos> blocked, List<Cell> seeds, boolean allowAirStop) {
        Route found = search(client, from, blocked, seeds, true, false, goal == null);
        // A connected surface route keeps the air bar full. Compare complete routes
        // when diving could save travel time even after diving, rising and refilling.
        if (stayAtAir || found != null && found.openDive()) return answer(found, false);
        if (goal != null || found == null) {
            Route dive = search(client, from, blocked, seeds, false, false, goal == null);
            boolean surfaceReachesGoal = found != null && inGoal(found.cells().getLast());
            if (dive != null && (found == null || inGoal(dive.cells().getLast())
                && (!surfaceReachesGoal || dive.cost() + airMargin < found.cost()))) found = dive;
        }
        // A walk can resume on land even if the only way out of a pool is behind us.
        // Keep directed swims and requested banks exact. Never enter water for this detour.
        if (found == null && allowBankDetour(allowAirStop, banks, shoreOnly, goal != null)) {
            found = search(client, from, blocked, seeds, true, false, true);
        }
        if (found == null && allowAirStop) return answer(search(client, from, blocked, seeds, false, true, false), true);
        return answer(found, false);
    }

    /** Take the plan if it is done within this tick's wait; on the client thread. */
    private Plan settle(Minecraft client) {
        Answer done;
        try {
            done = pending.get(PLAN_WAIT_MS, TimeUnit.MILLISECONDS);
        } catch (TimeoutException waiting) {
            return Plan.PENDING;
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            return Plan.PENDING;
        } catch (ExecutionException | CancellationException failed) {
            // The world changed under the read (a chunk unloaded): no route from this plan.
            done = new Answer(null, false);
        }
        pending = null;
        route = done.route();
        if (done.airStop()) airStops++;
        resetWaypoint();
        next = 0;
        return route != null ? Plan.ROUTE : Plan.NONE;
    }

    /** What a plan finished on a later tick means for the tick it lands in; null to drive on. */
    private Step answered(Ask ask, Plan done) {
        return switch (ask) {
            case PLAN -> done == Plan.ROUTE ? null : Step.NO_ROUTE;
            case AIR -> done == Plan.ROUTE ? null : Step.LOW_AIR;
            case BREATH -> breathed(done);
        };
    }

    /** While a plan is worked out the mover holds no key down. */
    private static void coast(Minecraft client) {
        client.options.keyUp.setDown(false);
        client.options.keyJump.setDown(false);
        client.options.keyShift.setDown(false);
        client.options.keySprint.setDown(false);
        client.player.setSprinting(false);
    }

    private void resetWaypoint() {
        bestGap = Double.POSITIVE_INFINITY;
        stalledTicks = 0;
    }

    Step tick(Minecraft client) {
        var player = client.player;
        if (Hazards.inHurtingFluid(player)) return Step.NO_ROUTE;
        if (player.isInWater()) entered = true;
        if (banks && entered && dryGround(client)) return Step.LANDED;
        if (pending != null) {
            Ask ask = asked;
            Plan done = settle(client);
            if (done == Plan.PENDING) {
                coast(client);
                return Step.MOVING;
            }
            Step answer = answered(ask, done);
            if (answer != null) return answer;
        }
        if (crossing) {
            Cell step = surfaceStep(client);
            if (step != null) {
                double gap = Vec3.atBottomCenterOf(surfaceDestination).subtract(player.position()).horizontalDistance();
                if (stalled(gap)) {
                    lastStall = step;
                    blockedCells.add(step.pos());
                    return Step.NO_ROUTE;
                }
                drive(client, step);
                return Step.MOVING;
            }
            Plan planned = plan(client);
            if (planned == Plan.PENDING) {
                coast(client);
                return Step.MOVING;
            }
            if (planned == Plan.NONE) return Step.NO_ROUTE;
        }
        if (route == null) return Step.NO_ROUTE;
        if (refill) {
            if (!reached(client, route.cells().getLast(), false)) refill = false;
            else if (player.getAirSupply() >= player.getMaxAirSupply()) {
                refill = false;
                return afterBreath(client);
            } else {
                drive(client, route.cells().getLast());
                return Step.MOVING;
            }
        }
        Cell target = route.cells().get(next);
        while (next + 1 < route.cells().size() && reached(client, target, true)) {
            target = route.cells().get(++next);
            resetWaypoint();
        }
        // A current (a rising bubble column) can carry the Body past cells it
        // aims at into a later water cell of the route: go on from there rather
        // than fight back down to the cell it skipped.
        for (int later = route.cells().size() - 1; later > next; later--) {
            Cell ahead = route.cells().get(later);
            if (ahead.mode() != Mode.BANK && ahead.pos().equals(player.blockPosition())) {
                next = later;
                target = ahead;
                resetWaypoint();
                break;
            }
        }
        // Head out in the column of the last water cell before a bank, the bank
        // is swum for at once, as a player at the wall holds forward and climbs
        // out. Waiting to float in that cell first, a Body a
        // bubble column threw over the surface fell back short of the lip each
        // time, with the cell's float never reached.
        if (target.mode() == Mode.FLOAT && next + 1 < route.cells().size()
                && route.cells().get(next + 1).mode() == Mode.BANK
                && !player.isEyeInFluid(FluidTags.WATER)
                && player.getBlockX() == target.pos().getX() && player.getBlockZ() == target.pos().getZ()) {
            target = route.cells().get(++next);
            resetWaypoint();
        }
        if (next == route.cells().size() - 1 && reached(client, target, false)) {
            if (target.mode() == Mode.BANK) return Step.LANDED;
            if (route.forAir()) {
                refill = true;
                if (player.getAirSupply() >= player.getMaxAirSupply()) {
                    refill = false;
                    return afterBreath(client);
                }
            } else if (goal != null && goal.isInGoal(player.blockPosition())) return Step.ARRIVED;
        }
        // Check with the latest air and current before starting the next submerged leg.
        if (!route.forAir() && target.mode() == Mode.DIVE && !airFits(client)) {
            submit(client, Ask.AIR, false);
            Plan toAir = settle(client);
            if (toAir == Plan.PENDING) {
                coast(client);
                return Step.MOVING;
            }
            if (toAir == Plan.NONE) return Step.LOW_AIR;
            target = route.cells().getFirst();
        }
        Cell live = target.mode() == Mode.BANK ? bank(client, target.pos()) : wetCell(client, target.pos());
        if (live == null || live.mode() != target.mode()) {
            Plan planned = plan(client);
            if (planned == Plan.PENDING) coast(client);
            return planned == Plan.NONE ? Step.NO_ROUTE : Step.MOVING;
        }
        target = live;
        if (stalled(player.position().distanceTo(target.aim()))) {
            // Only a newly blocked cell changes the search. Keep this mover,
            // its exclusions and its stroke counts for the whole swim.
            lastStall = target;
            if (blockedCells.add(target.pos()) && (shoreOnly || (banks && !entered))) {
                coast(client);
                return plan(client) == Plan.NONE ? Step.NO_ROUTE : Step.MOVING;
            }
            return Step.NO_ROUTE;
        }
        drive(client, target);
        return Step.MOVING;
    }

    private Step afterBreath(Minecraft client) {
        Plan planned = plan(client, Ask.BREATH);
        if (planned == Plan.PENDING) {
            coast(client);
            return Step.MOVING;
        }
        return breathed(planned);
    }

    private Step breathed(Plan planned) {
        if (planned == Plan.ROUTE) return Step.MOVING;
        // Only a requested submerged leg can be too deep for a full bar.
        return banks || surfaceDestination != null ? Step.NO_ROUTE : Step.LOW_AIR;
    }

    private boolean stalled(double distance) {
        if (distance < bestGap - 0.05) {
            bestGap = distance;
            stalledTicks = 0;
        } else if (++stalledTicks >= STALL_TICKS) return true;
        return false;
    }

    /**
     * An active route to a bank or air pocket is itself a way to breathe.
     * Use the remaining path from the actual feet, including the turn margin.
     * A planned dive with a possible return is not a route to air.
     */
    boolean reachingAir(Minecraft client) {
        return route != null && route.cells().getLast().air() && hasAirBudget(client);
    }

    boolean hasAirBudget(Minecraft client) {
        return pending == null && !crossing && route != null && stalledTicks < STALL_TICKS && airFits(client);
    }

    private boolean airFits(Minecraft client) {
        Vec3 from = client.player.position();
        double ticks = airMargin;
        if (route.openDive()) {
            if (!canDiveFast(client)) return false;
            // The faster return assumes that the straight shaft we just passed still opens to air.
            for (int index = next - 1; index >= 0; index--) {
                Cell above = route.cells().get(index);
                if (!stillWater(client, above.pos())) return false;
                if (above.mode() == Mode.FLOAT) {
                    Cell exit = wetCell(client, above.pos());
                    if (exit == null || !exit.air()) return false;
                    break;
                }
            }
        }
        for (int index = next; index < route.cells().size(); index++) {
            Cell cell = route.cells().get(index);
            if (route.openDive()) {
                if (!stillWater(client, cell.pos())) return false;
                ticks += Math.max(0, from.y - cell.aim().y) / OPEN_DESCENT;
            } else ticks += travel(client, from, cell);
            if (cell.air()) return ticks < client.player.getAirSupply();
            from = cell.aim();
        }
        return ticks + route.returnToAir() < client.player.getAirSupply();
    }

    private boolean reached(Minecraft client, Cell cell, boolean intermediate) {
        var player = client.player;
        if (cell.mode() == Mode.BANK) return dryGround(client) && player.blockPosition().equals(cell.pos());
        Vec3 delta = cell.aim().subtract(player.position());
        if (delta.horizontalDistanceSqr() > 0.32 * 0.32 || !player.isInWater()) return false;
        if (cell.mode() == Mode.FLOAT) {
            // Dipping the eyes on a stroke can carry the feet one cell down.
            // Only intermediate open water can be passed without a breath.
            if (delta.y < 0.3 && !player.isEyeInFluid(FluidTags.WATER)) return true;
            return intermediate && player.getBlockY() >= cell.pos().getY() - 1
                && surfaceStroke(client, cell, current(client));
        }
        return Math.abs(delta.y) < 0.40 && player.blockPosition().getY() == cell.pos().getY();
    }

    /** A surface stroke needs enough water for the upright player to dip the eyes.
     * Keep a breath stop and the last step onto a bank upright. */
    private boolean surfaceStroke(Minecraft client, Cell target, Current drift) {
        if (stayAtAir || target.mode() != Mode.FLOAT || refill || drift.bubble() != 0) return false;
        if (!crossing && (route.forAir() || next + 1 >= route.cells().size()
                || route.cells().get(next + 1).mode() != Mode.FLOAT)) return false;
        var player = client.player;
        return player.getFoodData().getFoodLevel() > 6
            && player.getAirSupply() > Math.max(airMargin, MineBotClientBody.SURFACE_BELOW_AIR)
            && water(client, target.pos().below()) && (swimming(client)
                || water(client, player.blockPosition().above()));
    }

    /** The game enters the swimming pose when the eyes are wet and the player
     * sprints forward. Release sneak as soon as it can swim along the look vector. */
    static void stroke(Minecraft client, boolean forward, boolean sprint, boolean rise, boolean sink) {
        var player = client.player;
        boolean ready = player.isSwimming() || player.isEyeInFluid(FluidTags.WATER);
        boolean run = forward && sprint && ready && player.getFoodData().getFoodLevel() > 6;
        client.options.keyUp.setDown(forward);
        client.options.keySprint.setDown(run);
        player.setSprinting(run);
        client.options.keyJump.setDown(rise);
        client.options.keyShift.setDown(sink && !run && !rise);
    }

    /** Stay over the water while refilling. A current carries a passive swimmer
     * out of a waterfall even after the eyes have reached air. */
    static void tread(Minecraft client, boolean rise) {
        var player = client.player;
        BlockPos feet = player.blockPosition();
        BlockPos support = water(client, feet) ? feet : feet.below();
        boolean steer = false;
        if (water(client, support)) {
            Vec3 correction = treadCorrection(Vec3.atBottomCenterOf(support).subtract(player.position()),
                                              player.getDeltaMovement());
            if (correction.horizontalDistance() > 0.17) {
                player.setYRot((float) Math.toDegrees(Math.atan2(correction.z, correction.x)) - 90f);
                steer = true;
            }
        }
        stroke(client, steer, false, rise, false);
    }

    // At normal swimming drag the next four velocity lengths approximate the
    // remaining coast. Leave vertical control entirely to the breathing stroke.
    static Vec3 treadCorrection(Vec3 toCentre, Vec3 velocity) {
        return new Vec3(toCentre.x - velocity.x * 4, 0, toCentre.z - velocity.z * 4);
    }

    /** Horizontal input while looking at a fixed target. Local x is left,
     * z is forward. Take the nearest of the eight keyboard directions. */
    static Vec3 balanceKeys(Vec3 toCentre, Vec3 velocity, float yaw) {
        Vec3 correction = treadCorrection(toCentre, velocity);
        if (correction.horizontalDistance() < .10) return Vec3.ZERO;
        Vec3 local = correction.normalize().yRot((float) Math.toRadians(yaw));
        double threshold = Math.sin(Math.PI / 8);
        return new Vec3(Math.abs(local.x) < threshold ? 0 : Math.signum(local.x), 0,
                        Math.abs(local.z) < threshold ? 0 : Math.signum(local.z));
    }

    static boolean flowingAtFeet(Minecraft client) {
        return current(client).velocity().horizontalDistanceSqr() > 1e-6;
    }

    static boolean alignDescent(Vec3 feet, BlockPos target, double width, boolean freeBelow) {
        if (freeBelow || feet.y < target.getY() + 1) return false;
        double offset = Math.max(Math.abs(target.getX() + .5 - feet.x), Math.abs(target.getZ() + .5 - feet.z));
        return offset + width / 2 > .5;
    }

    static boolean sinkStroke(boolean onGround, boolean surface, boolean dive, double vertical) {
        // Sneak at the shallow end brakes the last step off the ledge. It
        // can only help a descent once the feet are free of that support.
        return !onGround && (surface || dive && vertical < -.12);
    }

    private void drive(Minecraft client, Cell target) {
        var player = client.player;
        Vec3 delta = target.aim().subtract(player.position());
        Current drift = current(client);
        boolean wet = player.isInWater();
        boolean dive = wet && target.mode() == Mode.DIVE;
        boolean surface = wet && surfaceStroke(client, target, drift);
        boolean sprint = (dive || surface) && (player.isSwimming() || player.isEyeInFluid(FluidTags.WATER));
        // Sneak sinks a swimmer but also holds a player on a ledge. Even a
        // sliver of support under a heel can prevent entry into a water shaft.
        if (dive && !sprint && alignDescent(player.position(), target.pos(), player.getBbWidth(),
                !player.onGround() || clear(client, player.position().add(0, -.08, 0), .08))) {
            Vec3 correction = treadCorrection(delta, player.getDeltaMovement());
            player.setYRot((float) Math.toDegrees(Math.atan2(correction.z, correction.x)) - 90f);
            stroke(client, correction.horizontalDistance() > .17, false, false, false);
            recordStroke(client, drift, false);
            return;
        }
        double speed = dive || surface ? SPRINT_SPEED : FLOAT_SPEED;
        Vec3 desired = new Vec3(delta.x, 0, delta.z);
        if (desired.lengthSqr() > speed * speed) desired = desired.normalize().scale(speed);
        Vec3 aim = desired.subtract(drift.velocity().scale(FLOW_PUSH / (dive ? 0.1 : 0.2)));
        double flat = Math.hypot(aim.x, aim.z);
        if (flat > 0.015) player.setYRot((float) Math.toDegrees(Math.atan2(aim.z, aim.x)) - 90f);
        double vertical = delta.y - player.getDeltaMovement().y * 2.0;
        // A bubble doing the same work can carry the Body with jump and sneak released.
        // Not onto a bank: climbing out at the wall takes the jump held, bubble or not.
        boolean ridesBubble = target.mode() != Mode.BANK && drift.bubble() * vertical > 0;
        if (sprint) player.setXRot((float) Math.toDegrees(Math.atan2(-vertical, Math.max(0.35, delta.horizontalDistance()))));
        else player.setXRot(0);
        boolean forward = delta.horizontalDistance() > 0.17 || sprint && Math.abs(delta.y) > 0.15 || flat > 0.035;
        stroke(client, forward, dive || surface,
            !ridesBubble && !surface && (wet && !dive || dive && vertical > 0.18),
            !ridesBubble && sinkStroke(player.onGround(), surface, dive, vertical));
        recordStroke(client, drift, ridesBubble);
    }

    private void recordStroke(Minecraft client, Current drift, boolean ridesBubble) {
        var player = client.player;
        boolean wet = player.isInWater();
        // A sprint swimmer can breathe at the surface without reverting to a float.
        if (wet && player.isSwimming() && player.isSprinting()) sprintTicks++;
        else if (wet && !player.isEyeInFluid(FluidTags.WATER)) floatTicks++;
        if (wet && player.isEyeInFluid(FluidTags.WATER)) submergedTicks++;
        if (wet && drift.velocity().lengthSqr() > 0.001) flowTicks++;
        if (wet && ridesBubble) bubbleTicks++;
    }

    JsonObject diveBudget() {
        JsonObject budget = new JsonObject();
        budget.addProperty("extra_reserve_s", airMargin / 20.0);
        if (route != null && !route.forAir() && route.returnToAir() > 0) {
            budget.addProperty("planned_ascent_s", Math.ceil(route.returnToAir()) / 20.0);
        }
        return budget;
    }

    JsonObject progress() {
        JsonObject facts = new JsonObject();
        facts.addProperty("entered_water", entered);
        facts.addProperty("float_ticks", floatTicks);
        facts.addProperty("sprint_swim_ticks", sprintTicks);
        facts.addProperty("submerged_ticks", submergedTicks);
        facts.addProperty("current_ticks", flowTicks);
        facts.addProperty("ride_bubble_ticks", bubbleTicks);
        facts.addProperty("air_stops", airStops);
        if (lastStall != null) {
            facts.add("stalled_at", xyz(lastStall.pos()));
            facts.addProperty("stalled_mode", lastStall.mode().name().toLowerCase(java.util.Locale.ROOT));
        }
        return facts;
    }

    static BlockPos nearestExit(Minecraft client) {
        return exitSearch(client).get();
    }

    /** nearestExit worked out on the planner's thread: the bank lands on a later tick. */
    static Future<BlockPos> nearestExitLater(Minecraft client) {
        return PLANNER.submit(exitSearch(client)::get);
    }

    /** What the exit search reads of the Body, taken now; the search runs when the bank is asked for. */
    private static java.util.function.Supplier<BlockPos> exitSearch(Minecraft client) {
        WaterNavigation observer = new WaterNavigation(null, 0, true, AIR_MARGIN);
        List<Cell> seeds = observer.seeds(client);
        // From the top of this water column the surface alone reaches several
        // times farther in the same cells than the whole water does.
        BlockPos top = client.player.blockPosition();
        while (top.getY() + 1 < client.level.getMaxY() && water(client, top.above())) top = top.above();
        Cell surface = wetCell(client, top);
        From from = From.of(client);
        return () -> {
            Route exit = surface != null && surface.air()
                ? observer.search(client, from, Set.of(), List.of(surface), true, true, true) : null;
            if (exit == null) exit = observer.search(client, from, Set.of(), seeds, false, true, true);
            return exit == null ? null : exit.cells().getLast().pos();
        };
    }

    private static JsonArray xyz(BlockPos cell) {
        JsonArray point = new JsonArray();
        point.add(cell.getX());
        point.add(cell.getY());
        point.add(cell.getZ());
        return point;
    }

    static JsonObject facts(Minecraft client, BlockPos exit, WaterNavigation mover) {
        BlockPos feet = client.player.blockPosition();
        if (!water(client, feet)) feet = feet.below();
        BlockPos top = feet;
        while (top.getY() + 1 < client.level.getMaxY() && water(client, top.above())) top = top.above();
        JsonObject facts = new JsonObject();
        if (water(client, top)) facts.addProperty("depth", Math.max(0, surface(client, top) - client.player.getY()));
        facts.addProperty("air", client.player.getAirSupply());
        facts.addProperty("max_air", client.player.getMaxAirSupply());
        facts.addProperty("eyes_underwater", client.player.isEyeInFluid(FluidTags.WATER));
        Vec3 flow = current(client).velocity();
        JsonArray vector = new JsonArray();
        vector.add(flow.x);
        vector.add(flow.y);
        vector.add(flow.z);
        facts.add("current", vector);
        facts.addProperty("flow_hazard", flowHazard(client, flow));
        if (exit != null) facts.add("exit", xyz(exit));
        facts.addProperty("lava_adjacent", lavaAdjacent(client, feet));
        JsonArray blocked = new JsonArray();
        BlockPos here = client.player.blockPosition();
        if (mover != null) mover.blockedCells.stream().filter(pos -> pos.distManhattan(here) <= 16)
            .sorted(java.util.Comparator.comparingInt((BlockPos pos) -> pos.distManhattan(here)).thenComparingLong(BlockPos::asLong))
            .limit(8).forEach(pos -> blocked.add(xyz(pos)));
        facts.add("blocked_cells", blocked);
        return facts;
    }
}
