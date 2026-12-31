package dev.minebot.client.body;

import baritone.pathing.path.PathExecutor;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import it.unimi.dsi.fastutil.longs.Long2FloatOpenHashMap;
import it.unimi.dsi.fastutil.longs.Long2ByteOpenHashMap;
import it.unimi.dsi.fastutil.longs.Long2ObjectOpenHashMap;
import it.unimi.dsi.fastutil.longs.LongArrayList;
import it.unimi.dsi.fastutil.longs.LongOpenHashSet;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.function.LongPredicate;
import java.util.function.Predicate;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.HolderLookup;
import net.minecraft.core.registries.Registries;
import net.minecraft.resources.ResourceKey;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.enchantment.Enchantment;
import net.minecraft.world.item.enchantment.EnchantmentHelper;
import net.minecraft.world.item.enchantment.Enchantments;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.tags.FluidTags;
import net.minecraft.util.Mth;
import net.minecraft.world.damagesource.CombatRules;
import net.minecraft.world.damagesource.DamageSource;
import net.minecraft.world.effect.MobEffects;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.Mob;
import net.minecraft.world.entity.ai.attributes.Attributes;
import net.minecraft.world.entity.ai.navigation.GroundPathNavigation;
import net.minecraft.world.entity.ai.navigation.WallClimberNavigation;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.entity.projectile.hurtingprojectile.LargeFireball;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.pathfinder.PathComputationType;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

/**
 * Who can hurt the Body in a cell, how and how soon: the one derivation every
 * judgment of harm reads.
 *
 * Each creature that can turn on the Body is walked out once a sampling, cell
 * by cell, as the game's mobs walk: room as their pathfinding takes it (a
 * closed door or a fence is none), ground under it or water, a block up, a
 * fall no deeper than the creature takes; a wall climber up walls too; a
 * creature with no ground legs goes by the straight line. The seconds it can
 * first stand in each cell within the horizon answer both "who can reach this
 * cell" (at) and "where can this creature be within T" (
 * Table.earliestAt, the Baritone cost of going near mobs).
 *
 * Times are the earliest a creature CAN be somewhere, not that it will come:
 * whether it has the Body as its target is not seen. A walk goes toward the
 * Body's cell first; where it cannot be made out (no ground legs, or past the
 * cell budget) its straight line at its pace stands in, and past the budget
 * also the seconds its walk toward the Body had reached: never later. What a creature does is read from
 * Mobs; no kind of creature is named here. A place that takes health is read
 * from Hazards and the Body's own hurting-place reading.
 */
final class Exposure {
    private Exposure() {}

    /** Seconds ahead a query looks unless asked otherwise. */
    static final double HORIZON_S = 10.0;
    /** Blocks around the Body within which creatures are walked out. */
    static final int RADIUS = 24;
    /** Same loaded area as the client entity observation. Only local sources get a walk. */
    static final int ENTITY_RADIUS = 72;
    /** Match the flight sample sent to Decision without extending creature walks. */
    static final int FLIGHT_RADIUS = 48;
    /** Cells a query takes at most. */
    static final int MOST_CELLS = 32;
    // Cells walked per creature and per sampling, and in all: past them a
    // creature is taken by its bound (Walk.bound), which is never later.
    private static final int SOURCE_CELLS = 4000;
    private static final int TOTAL_CELLS = 50_000;
    // Sight lines a shooter's walk is tried for in one query, spread evenly
    // over its cells in the order it reaches them; when none of them sees and
    // cells are left unlooked from, the shooter stands as a source unchecked.
    static final int SIGHT_TRIES = 64;
    // A melee strike lands only on what the striker sees
    // (MeleeAttackGoal.canPerformAttack: getSensing().hasLineOfSight).

    /**
     * One creature as the walks need it, read on the render thread: where it
     * stands, how fast it goes, how it gets about. The walks read only these
     * and the world's blocks, so they can run off the render thread.
     */
    record Mover(Entity source, Vec3 position, long cell, double pace, String way, float width, int height, int fall, Strike strike,
                 long toward) {
        static Mover of(Minecraft client, Entity source) {
            return of(client, source, false);
        }

        static Mover of(Minecraft client, Entity source, boolean directOnly) {
            double pace = directOnly ? 0 : Mobs.pace(source);
            String way;
            if (directOnly) way = "direct";
            else if (pace <= 0.0) way = "here";
            // A passenger's feet are above its mount. A foot route from
            // that cell would prove neither clearance nor a path for both.
            else if (source.isPassenger()) way = "line";
            else if (Mobs.swimming(source) && Double.isFinite(pace)) way = "swim";
            // A flier's navigation may still be the ground one: whether it flies is read from Mobs.
            else if (!(source instanceof Mob mob) || Mobs.of(source).flies() || !(mob.getNavigation() instanceof GroundPathNavigation)
                || Double.isInfinite(pace)) way = "line";
            else way = mob.getNavigation() instanceof WallClimberNavigation ? "climb" : "walk";
            int fall = source instanceof Mob mob ? Math.max(0, mob.getMaxFallDistance()) : 0;
            // The Body's cell when sampled: each walk goes toward it first (Exposure.walk).
            long toward = client != null && client.player != null ? client.player.blockPosition().asLong() : source.blockPosition().asLong();
            return new Mover(source, source.position(), source.blockPosition().asLong(), pace, way,
                source.getBbWidth(), Math.max(1, (int) Math.ceil(source.getBbHeight())), fall, Strike.of(client, source), toward);
        }
    }

    /**
     * What one creature does to the Body when it strikes, read on the render
     * thread so the strike table can be built off it: one blow through the
     * Body's armour, its reach and height, and, for a blast, what it takes
     * through the armour at each quarter block from its centre, seen whole.
     */
    record Strike(double blow, double reach, double height, double bodyHeight, Mobs.Blast blast, boolean swelling,
                  float[] blastByQuarter) {
        static final Strike NONE = new Strike(0.0, 0.0, 0.0, 0.0, null, false, new float[0]);

        static Strike of(Minecraft client, Entity source) {
            if (client == null || client.player == null || client.level == null) return NONE;
            double blow = Mobs.blow(source, client.level.getDifficulty());
            double health = blow > 0.0 ? afterArmour(client, blow, client.level.damageSources().generic(), "melee") : 0.0;
            double reach = health > 0.0 ? Mobs.reach(source, client.player) : 0.0;
            Mobs.Blast blast = Mobs.blast(source);
            float[] byQuarter = new float[0];
            if (blast != null) {
                double diameter = blast.hurtsWithin();
                byQuarter = new float[(int) Math.ceil(diameter * 4.0) + 1];
                for (int i = 0; i < byQuarter.length; i++) {
                    double impact = 1.0 - i / 4.0 / diameter;
                    if (impact <= 0.0) continue;
                    double damage = rawBlast(impact, diameter);
                    byQuarter[i] = (float) afterArmour(client, Mobs.scaled(damage, client.level.getDifficulty()),
                        client.level.damageSources().explosion(null, null), "blast");
                }
            }
            return new Strike(health, reach, source.getBbHeight(), client.player.getBbHeight(), blast,
                blast != null && Mobs.swelling(source), byQuarter);
        }

        /** What its blast takes of the Body this far from its centre, seen whole; the nearer quarter, so never less. */
        float blastAt(double distance) {
            int quarter = (int) Math.floor(Math.max(0.0, distance) * 4.0);
            return quarter >= blastByQuarter.length ? 0.0f : blastByQuarter[quarter];
        }
    }

    /**
     * One creature's walk: the second it can first stand in each cell it
     * reaches within the horizon. A walk cut short by the cell budget knows
     * its cells exactly up to cutS, the soonest a cell it did not get to can
     * be reached by way of the Body's cell (the walk goes toward it first);
     * of a cell it did not get to only a bound is known, never later than
     * the truth (bound).
     */
    static final class Walk {
        final Entity source;
        final Vec3 position;
        final String via;
        final String way;
        final double pace;
        final Long2FloatOpenHashMap at;
        final long[] order;
        final Strike strike;
        final long toward;
        final int fall;
        // +inf: the walk got to every cell it can reach within the horizon; -inf: no walk, the straight line only.
        final float cutS;

        Walk(Mover mover, String via, Long2FloatOpenHashMap at, long[] order) {
            this(mover, via, at, order, at == null ? Float.NEGATIVE_INFINITY : Float.POSITIVE_INFINITY);
        }

        Walk(Mover mover, String via, Long2FloatOpenHashMap at, long[] order, float cutS) {
            this.strike = mover.strike();
            this.source = mover.source();
            this.position = mover.position();
            this.via = via;
            this.way = mover.way();
            this.pace = mover.pace();
            this.at = at;
            this.order = order;
            this.toward = mover.toward();
            this.fall = mover.fall();
            this.cutS = cutS;
        }

        /** The earliest second it can stand in this cell; +inf when not within the horizon. */
        float at(BlockPos cell) {
            if (at == null) return line(Vec3.atBottomCenterOf(cell), 0.0);
            float known = at.get(cell.asLong());
            return Float.isFinite(known) ? known : bound(Vec3.atBottomCenterOf(cell), 0.0);
        }

        /** Not walked out: the straight line, or a walk cut short (cutS). */
        boolean cut() {
            return cutS != Float.POSITIVE_INFINITY;
        }

        /** How it got to this cell: its own way when its walk stood there, "unwalked" when only bounded. */
        String viaAt(BlockPos cell) {
            return cell != null && at != null && Float.isFinite(at.get(cell.asLong())) ? way : "unwalked";
        }

        /**
         * Of the cells its walk did not get to: the soonest it can come within
         * so far of this point, +inf past the horizon. The straight line, and
         * for a walk cut short, the time its walk toward the Body's cell had
         * reached less the most a heuristic step back from it saves.
         */
        float bound(Vec3 point, double within) {
            if (cutS == Float.POSITIVE_INFINITY) return Float.POSITIVE_INFINITY;
            float straight = line(point, within);
            if (cutS == Float.NEGATIVE_INFINITY || pace <= 0.0) return straight;
            // A cell within so far of the point is at most that far (and the width of a cell) from the point's own
            // cell, and the heuristic gains at most a step a block.
            double ahead = ahead(BlockPos.containing(point).asLong(), toward, (float) (1.0 / pace), fall)
                + (within > 0.0 ? (within + 1.5) / pace : 0.0);
            double seconds = Math.max(straight, cutS - ahead);
            return seconds <= HORIZON_S ? (float) seconds : Float.POSITIVE_INFINITY;
        }

        /** By the straight line: the second it comes within so far of this point. */
        float line(Vec3 point, double within) {
            double off = Math.max(0.0, position.distanceTo(point) - within);
            if (off <= 0.0) return 0.0f;
            if (pace <= 0.0) return Float.POSITIVE_INFINITY;
            double seconds = off / pace;
            return seconds <= HORIZON_S ? (float) seconds : Float.POSITIVE_INFINITY;
        }
    }

    /** One sampling: every creature's walk. Immutable once published; read from any thread. */
    static final class Table {
        final long tick;
        final List<Walk> walks;
        final double millis;
        final int cells;
        final Long2ObjectOpenHashMap<float[]> strikes;

        Table(long tick, List<Walk> walks, double millis, int cells, Long2ObjectOpenHashMap<float[]> strikes) {
            this.strikes = strikes;
            this.tick = tick;
            this.walks = walks;
            this.millis = millis;
            this.cells = cells;
        }

        /** Whether this sampling took this creature in (by its walk or its straight line); one newer than it did not. */
        boolean covers(Entity entity) {
            for (Walk walk : walks) if (walk.source == entity) return true;
            return false;
        }

        /** Earliest arrival in seconds. Returns positive infinity if no creature can reach this cell. */
        float earliestAt(BlockPos cell) {
            float best = Float.POSITIVE_INFINITY;
            for (Walk walk : walks) best = Math.min(best, walk.at(cell));
            return best;
        }

        /**
         * For pricing a path: the earliest second any creature can strike a
         * Body standing in this cell, and the most one strike takes through
         * its armour; {+inf, 0} for none within the horizon. Sight is not
         * checked, so it says a strike sooner and harder, never later.
         */
        float[] strikeAt(BlockPos cell) {
            return strikeAt(cell, Double.POSITIVE_INFINITY);
        }

        float[] strikeAt(BlockPos cell, double horizonS) {
            float[] known = strikes.get(cell.asLong());
            float earliest = known != null && known[0] <= horizonS ? known[0] : Float.POSITIVE_INFINITY;
            float health = 0.0f;
            if (known != null) {
                for (int i = 0; i < known.length && known[i] <= horizonS; i += 2) health = known[i + 1];
            }
            Vec3 feet = Vec3.atBottomCenterOf(cell);
            for (Walk walk : walks) {
                Strike strike = walk.strike;
                if (strike.swelling()) {
                    // Swelling already: it blows where it stands once its fuse runs out.
                    float hurt = strike.blastAt(walk.position.distanceTo(feet));
                    if (hurt > 0.0f && strike.blast().fuseLeftS() <= horizonS) {
                        earliest = Math.min(earliest, (float) strike.blast().fuseLeftS());
                        health = Math.max(health, hurt);
                    }
                    continue;
                }
                if (!walk.cut()) continue;
                if (strike.blow() > 0.0 && strike.reach() > 0.0) {
                    float t = walk.bound(feet, strike.reach());
                    if (t <= HORIZON_S && t <= horizonS) {
                        earliest = Math.min(earliest, t);
                        health = Math.max(health, (float) strike.blow());
                    }
                }
                if (strike.blast() != null) {
                    float t = walk.bound(feet, strike.blast().swellsWithin());
                    if (t <= HORIZON_S && t + strike.blast().fuseLeftS() <= horizonS) {
                        earliest = Math.min(earliest, t + (float) strike.blast().fuseLeftS());
                        health = Math.max(health, strike.blastAt(0.0));
                    }
                }
            }
            return new float[] {earliest, health};
        }
    }

    private static volatile Table latest = new Table(-1L, List.of(), 0.0, 0, new Long2ObjectOpenHashMap<>());
    private static final java.util.concurrent.atomic.AtomicBoolean walking = new java.util.concurrent.atomic.AtomicBoolean();
    private static final java.util.concurrent.ExecutorService WALKER = java.util.concurrent.Executors.newSingleThreadExecutor(runnable -> {
        Thread thread = new Thread(runnable, "minebot-exposure");
        thread.setDaemon(true);
        thread.setPriority(Thread.NORM_PRIORITY - 1);
        return thread;
    });
    private static volatile String lastError;

    /** The last sampling's walks; tick -1 before the first. */
    static Table latest() {
        return latest;
    }

    /** The last error a walk off the render thread met (a chunk unloaded under it), or null. */
    static String lastError() {
        return lastError;
    }

    static boolean distantShooter(Mobs.Shots shots, double distanceSquared, boolean hitUs, boolean visiblyAiming) {
        return hitUs && distanceSquared <= shots.trackingRange() * shots.trackingRange()
            || visiblyAiming && distanceSquared <= shots.range() * shots.range();
    }

    /** The creatures around the Body that can turn on it, nearest first; on the render thread. */
    static List<Mover> movers(Minecraft client, Predicate<Entity> canTurnOnBody) {
        Player player = client.player;
        AABB local = player.getBoundingBox().inflate(RADIUS);
        List<Mover> movers = new ArrayList<>();
        for (Entity source : client.level.getEntities(player, player.getBoundingBox().inflate(ENTITY_RADIUS),
                entity -> entity.isAlive() && canTurnOnBody.test(entity))) {
            if (local.intersects(source.getBoundingBox())) {
                movers.add(Mover.of(client, source));
                continue;
            }
            // Beyond the walk budget, price only observed shooters from their actual position.
            // The same shot() ray checks cover here, at candidate steps and behind planned walls.
            Mobs.Shots shots = Mobs.shoots(source, client.level.getDifficulty());
            if (shots == null) continue;
            Vec3 aim = player.getEyePosition().subtract(source.getEyePosition());
            boolean attacking = Mobs.charging(source) || source instanceof Mob mob && mob.isAggressive();
            if (!distantShooter(shots, aim.lengthSqr(), MineBotClientBody.attackedBody(source),
                    attacking && Mobs.facingBody(source, aim) && MineBotClientBody.visibleHitboxPoint(client, source) != null)) continue;
            movers.add(Mover.of(client, source, true));
        }
        movers.sort(Comparator.comparingDouble(m -> m.source().distanceToSqr(player)));
        return movers;
    }

    /**
     * Starts a sampling off the render thread unless one still runs; the
     * walks are published when done. Reads on the render thread only which
     * creatures there are and how each gets about.
     */
    static void refreshSoon(Minecraft client, List<Mover> movers) {
        if (!walking.compareAndSet(false, true)) return;
        Level level = client.level;
        long tick = level.getGameTime();
        WALKER.execute(() -> {
            try {
                Table walked = walkAll(level, tick, movers);
                // A walk begun before a sampling made at once (a respawn) is older than it.
                if (walked.tick >= latest.tick) latest = walked;
                lastError = null;
            } catch (Throwable error) {
                lastError = error.toString();
            } finally {
                walking.set(false);
            }
        });
    }

    /** A sampling made at once on the calling thread (a world read asked for it). */
    static Table refreshNow(Minecraft client, Predicate<Entity> canTurnOnBody) {
        Table table = walkAll(client.level, client.level.getGameTime(), movers(client, canTurnOnBody));
        latest = table;
        return table;
    }

    private static Table walkAll(Level level, long tick, List<Mover> movers) {
        return walkAll(level, tick, movers, new Blocks(level, null));
    }

    private static Table walkAll(Level level, long tick, List<Mover> movers, Blocks blocks) {
        long started = System.nanoTime();
        List<Walk> walks = new ArrayList<>();
        int budget = TOTAL_CELLS;
        for (Mover mover : movers) {
            Walk walk = walkOf(blocks, mover, Math.min(SOURCE_CELLS, budget));
            if (!"here".equals(walk.via)) budget -= walk.order.length;
            walks.add(walk);
        }
        Long2ObjectOpenHashMap<float[]> strikes = strikes(walks);
        return new Table(tick, List.copyOf(walks), (System.nanoTime() - started) / 1e6, TOTAL_CELLS - budget, strikes);
    }

    /**
     * The strike table: for every cell a creature's walk can bring it to
     * strike a Body standing there, the earliest second and the most one
     * strike takes. Built once a sampling is walked; read from any thread.
     * Sight is not checked, so it says a strike sooner and harder, never
     * later. A swelling blast, creatures going by the straight line and the
     * cells a walk cut short did not get to are answered at the query.
     */
    private static Long2ObjectOpenHashMap<float[]> strikes(List<Walk> walks) {
        Long2ObjectOpenHashMap<float[]> table = new Long2ObjectOpenHashMap<>();
        for (Walk walk : walks) {
            Strike strike = walk.strike;
            if (walk.at == null || strike.swelling()) continue;
            if (strike.blow() > 0.0 && strike.reach() > 0.0) {
                double reach = strike.reach();
                int r = (int) Math.ceil(reach);
                List<int[]> offsets = new ArrayList<>();
                for (int dy = -(int) Math.ceil(strike.height()); dy <= (int) Math.ceil(strike.bodyHeight()); dy++) {
                    // Its box and the Body's must overlap in height for the blow to land.
                    if (dy + strike.height() <= 0.0 || dy >= strike.bodyHeight()) continue;
                    for (int dx = -r; dx <= r; dx++) {
                        for (int dz = -r; dz <= r; dz++) {
                            if (dx * dx + dz * dz <= reach * reach) offsets.add(new int[] {dx, dy, dz});
                        }
                    }
                }
                for (long stand : walk.order) {
                    float t = walk.at.get(stand);
                    if (t > HORIZON_S) continue;
                    int x = BlockPos.getX(stand), y = BlockPos.getY(stand), z = BlockPos.getZ(stand);
                    for (int[] d : offsets) strikeNote(table, BlockPos.asLong(x - d[0], y - d[1], z - d[2]), t, (float) strike.blow());
                }
            }
            if (strike.blast() != null) {
                double within = strike.blast().swellsWithin();
                int r = (int) Math.ceil(within);
                float fuse = (float) strike.blast().fuseLeftS();
                for (long stand : walk.order) {
                    float t = walk.at.get(stand);
                    if (t > HORIZON_S) continue;
                    int x = BlockPos.getX(stand), y = BlockPos.getY(stand), z = BlockPos.getZ(stand);
                    for (int dy = -r; dy <= r; dy++) {
                        for (int dx = -r; dx <= r; dx++) {
                            for (int dz = -r; dz <= r; dz++) {
                                int off2 = dx * dx + dy * dy + dz * dz;
                                if (off2 > within * within) continue;
                                float hurt = strike.blastAt(Math.sqrt(off2));
                                if (hurt > 0.0f) strikeNote(table, BlockPos.asLong(x + dx, y + dy, z + dz), t + fuse, hurt);
                            }
                        }
                    }
                }
            }
        }
        return table;
    }

    // Keep only increases in the worst hit over time. A weak hit now and
    // a lethal blast later must not turn into a lethal hit now. Most cells
    // still have one pair, even after visiting many stands for the same mob.
    static void strikeNote(Long2ObjectOpenHashMap<float[]> table, long cell, float earliest, float health) {
        float[] known = table.get(cell);
        if (known == null) {
            table.put(cell, new float[] {earliest, health});
            return;
        }
        int start = 0;
        while (start < known.length && known[start] <= earliest) {
            if (known[start + 1] >= health) return;
            if (known[start] == earliest) break;
            start += 2;
        }
        int end = start;
        while (end < known.length && known[end + 1] <= health) end += 2;
        if (end != start + 2) {
            float[] updated = new float[known.length + 2 - (end - start)];
            System.arraycopy(known, 0, updated, 0, start);
            System.arraycopy(known, end, updated, start + 2, known.length - end);
            table.put(cell, updated);
            known = updated;
        }
        known[start] = earliest;
        known[start + 1] = health;
    }

    /** How one creature gets about: in place, by its walk, or by the straight line. */
    private static Walk walkOf(Blocks blocks, Mover mover, int cells) {
        if ("direct".equals(mover.way())) return new Walk(mover, "direct", null, new long[0], Float.POSITIVE_INFINITY);
        if ("here".equals(mover.way())) {
            Long2FloatOpenHashMap at = new Long2FloatOpenHashMap();
            at.defaultReturnValue(Float.POSITIVE_INFINITY);
            at.put(mover.cell(), 0.0f);
            return new Walk(mover, "here", at, new long[] {mover.cell()});
        }
        if ("line".equals(mover.way())) return new Walk(mover, "line", null, new long[0]);
        // No cells left to walk: a creature that walks is taken by its straight line, its way not made out.
        if (cells <= 0) return new Walk(mover, "unwalked", null, new long[0]);
        return walk(blocks, mover, cells);
    }

    /**
     * The blocks the walks of one sampling read, each read once: a cell is
     * looked at by up to eight neighbours of every creature's walk.
     */
    private static final class Blocks {
        final Level level;
        final LongOpenHashSet blocked;
        // Cells supposed taken away: air to every creature.
        final LongOpenHashSet removed;
        // Per cell: bit 0 known, bit 1 a creature passes through it, bit 2 known ground, bit 3 ground or water.
        final Long2ByteOpenHashMap known = new Long2ByteOpenHashMap();
        final BlockPos.MutableBlockPos probe = new BlockPos.MutableBlockPos();

        Blocks(Level level, LongOpenHashSet blocked) {
            this(level, blocked, null);
        }

        Blocks(Level level, LongOpenHashSet blocked, LongOpenHashSet removed) {
            this.level = level;
            this.blocked = blocked;
            this.removed = removed != null && removed.isEmpty() ? null : removed;
        }

        /** A creature passes through the cell: loaded, its pathfinding takes it, it does not hurt. */
        boolean passes(long cell) {
            byte bits = known.get(cell);
            if ((bits & 1) != 0) return (bits & 2) != 0;
            boolean pass;
            if (blocked != null && blocked.contains(cell)) {
                pass = false;
            } else if (removed != null && removed.contains(cell)) {
                pass = true;
            } else {
                probe.set(BlockPos.getX(cell), BlockPos.getY(cell), BlockPos.getZ(cell));
                if (!Hazards.loaded(level, probe)) {
                    pass = false;
                } else {
                    BlockState state = level.getBlockState(probe);
                    pass = Hazards.inside(state) == null && (state.isPathfindable(PathComputationType.LAND)
                        || state.getFluidState().is(FluidTags.WATER) && state.getCollisionShape(level, probe).isEmpty());
                }
            }
            known.put(cell, (byte) (bits | 1 | (pass ? 2 : 0)));
            return pass;
        }

        /** Ground under the cell to stand on, or water in it to swim in. */
        boolean stands(long cell) {
            byte bits = known.get(cell);
            if ((bits & 4) != 0) return (bits & 8) != 0;
            probe.set(BlockPos.getX(cell), BlockPos.getY(cell), BlockPos.getZ(cell));
            boolean stands = (removed == null || !removed.contains(cell)) && level.getFluidState(probe).is(FluidTags.WATER);
            if (!stands) {
                long below = BlockPos.offset(cell, 0, -1, 0);
                probe.set(BlockPos.getX(below), BlockPos.getY(below), BlockPos.getZ(below));
                stands = (blocked != null && blocked.contains(below))
                    || ((removed == null || !removed.contains(below))
                        && !level.getBlockState(probe).getCollisionShape(level, probe).isEmpty());
            }
            known.put(cell, (byte) (known.get(cell) | 4 | (stands ? 8 : 0)));
            return stands;
        }

        boolean solid(long cell) {
            if (blocked != null && blocked.contains(cell)) return true;
            if (removed != null && removed.contains(cell)) return false;
            probe.set(BlockPos.getX(cell), BlockPos.getY(cell), BlockPos.getZ(cell));
            return !level.getBlockState(probe).getCollisionShape(level, probe).isEmpty();
        }

    }

    /** Minimum square of columns that can hold the walker. For an even
     * number the centre can be on either side of a cell boundary. Require
     * the same square all the way up. Any support under it can carry it. */
    static final class Footprint {
        private static final byte BLOCKED = 1, OPEN = 2, SUPPORTED = 3;
        final int width, height;
        private final LongPredicate passes, ground;
        private final Long2ByteOpenHashMap known;

        Footprint(double width, int height, LongPredicate passes, LongPredicate ground) {
            this.width = Math.max(1, (int) Math.ceil(width));
            this.height = height;
            this.passes = passes;
            this.ground = ground;
            this.known = this.width == 1 ? null : new Long2ByteOpenHashMap();
        }

        private boolean column(long cell) {
            for (int i = 0; i < height; i++) if (!passes.test(BlockPos.offset(cell, 0, i, 0))) return false;
            return true;
        }

        boolean open(long cell) {
            return width == 1 ? column(cell) : space(cell) != BLOCKED;
        }

        boolean stands(long cell) {
            return width == 1 ? ground.test(cell) : space(cell) == SUPPORTED;
        }

        private byte space(long cell) {
            byte value = known.get(cell);
            if (value != 0) return value;
            value = BLOCKED;
            if (column(cell)) {
                int lo = -width / 2, hi = -(width - 1) / 2;
                for (int x = lo; x <= hi && value != SUPPORTED; x++) {
                    for (int z = lo; z <= hi && value != SUPPORTED; z++) {
                        value = (byte) Math.max(value, square(BlockPos.offset(cell, x, 0, z)));
                    }
                }
            }
            known.put(cell, value);
            return value;
        }

        private byte square(long corner) {
            boolean supported = false;
            for (int x = 0; x < width; x++) {
                for (int z = 0; z < width; z++) {
                    long p = BlockPos.offset(corner, x, 0, z);
                    if (!column(p)) return BLOCKED;
                    if (!supported && ground.test(p)) supported = true;
                }
            }
            return supported ? SUPPORTED : OPEN;
        }
    }

    private static final int[][] DIRS = {{1, 0}, {-1, 0}, {0, 1}, {0, -1}, {1, 1}, {1, -1}, {-1, 1}, {-1, -1}};

    /**
     * The creature's cells within the horizon, by the second it first stands
     * in each; blocked cells are taken as solid. The walk takes its cells
     * soonest by way of the Body's cell first (by their second plus the
     * fewest seconds left from them to the Body's cell, ahead), so with the
     * cells budget spent the Body's own cell is known first: reached, or
     * not reached before cutS. Every cell it can reach within the horizon is
     * still walked when the budget allows, each at its exact second.
     */
    static Walk walk(Blocks blocks, Mover mover, int cells) {
        boolean climbs = "climb".equals(mover.way());
        boolean swims = "swim".equals(mover.way());
        Footprint room = new Footprint(mover.width(), mover.height(), blocks::passes, blocks::stands);
        int fall = mover.fall();
        Long2FloatOpenHashMap at = new Long2FloatOpenHashMap();
        at.defaultReturnValue(Float.POSITIVE_INFINITY);
        LongArrayList order = new LongArrayList();
        LongOpenHashSet done = new LongOpenHashSet();
        Heap heap = new Heap();
        long start = mover.cell();
        long toward = mover.toward();
        float step = (float) (1.0 / mover.pace());
        at.put(start, 0.0f);
        heap.push(start, ahead(start, toward, step, fall));
        boolean cut = false;
        float cutS = Float.POSITIVE_INFINITY;
        while (heap.size > 0) {
            float by = heap.topSeconds();
            long from = heap.pop();
            float seconds = at.get(from);
            if (done.contains(from) || by > seconds + ahead(from, toward, step, fall) + 1e-3f) continue;
            if (order.size() >= cells) {
                cut = true;
                cutS = by;
                break;
            }
            done.add(from);
            order.add(from);
            blocks.probe.set(BlockPos.getX(from), BlockPos.getY(from), BlockPos.getZ(from));
            // The wading penalty applies to walkers. A swimming navigator can
            // also change depth wherever its full height fits in the column.
            boolean wet = blocks.level.getFluidState(blocks.probe).is(FluidTags.WATER);
            float cost = step * (wet && !swims ? 2.0f : 1.0f);
            if (wet && swims) {
                for (int dy = -1; dy <= 1; dy += 2) {
                    long to = BlockPos.offset(from, 0, dy, 0);
                    blocks.probe.set(BlockPos.getX(to), BlockPos.getY(to), BlockPos.getZ(to));
                    if (blocks.level.getFluidState(blocks.probe).is(FluidTags.WATER) && room.open(to))
                        relax(at, heap, to, seconds + cost, toward, step, fall);
                }
            }
            for (int[] dir : DIRS) {
                boolean diagonal = dir[0] != 0 && dir[1] != 0;
                if (diagonal && !(room.open(BlockPos.offset(from, dir[0], 0, 0))
                    && room.open(BlockPos.offset(from, 0, 0, dir[1])))) continue;
                long to = stepTo(room, from, dir[0], dir[1], fall);
                if (to != NONE) relax(at, heap, to, seconds + cost * (diagonal ? 1.4142f : 1.0f), toward, step, fall);
            }
            if (climbs && wallBeside(blocks, from, room.width) && room.open(BlockPos.offset(from, 0, 1, 0))) {
                relax(at, heap, BlockPos.offset(from, 0, 1, 0), seconds + cost, toward, step, fall);
            }
        }
        long[] walked = order.toLongArray();
        if (!cut) return new Walk(mover, mover.way(), at, bySeconds(walked, at), Float.POSITIVE_INFINITY);
        // Cut short: only the cells it got to are known; of the rest the bound (Walk.bound) is said.
        Long2FloatOpenHashMap exact = new Long2FloatOpenHashMap(walked.length);
        exact.defaultReturnValue(Float.POSITIVE_INFINITY);
        for (long cell : walked) exact.put(cell, at.get(cell));
        return new Walk(mover, "unwalked", exact, bySeconds(walked, exact), cutS);
    }

    /** The cells in the order of the second it first stands in each. */
    private static long[] bySeconds(long[] cells, Long2FloatOpenHashMap at) {
        long[] keyed = new long[cells.length];
        // Seconds are never negative, so their float bits sort as they do.
        for (int i = 0; i < cells.length; i++) keyed[i] = ((long) Float.floatToIntBits(at.get(cells[i])) << 32) | i;
        java.util.Arrays.sort(keyed);
        long[] sorted = new long[cells.length];
        for (int i = 0; i < cells.length; i++) sorted[i] = cells[(int) keyed[i]];
        return sorted;
    }

    /**
     * The fewest seconds left from this cell to the Body's cell at this step
     * a block: a step takes at most a block sideways, a block up, or a fall
     * down; never more than a walk takes, so the walk's order finds the
     * soonest second of each cell.
     */
    static float ahead(long cell, long toward, float step, int fall) {
        double dx = BlockPos.getX(toward) - BlockPos.getX(cell), dz = BlockPos.getZ(toward) - BlockPos.getZ(cell);
        int dy = BlockPos.getY(toward) - BlockPos.getY(cell);
        double blocks = Math.max(Math.sqrt(dx * dx + dz * dz), dy > 0 ? dy : -dy / (double) (fall + 1));
        return (float) (blocks * step);
    }

    private static final long NONE = Long.MIN_VALUE;

    private static void relax(Long2FloatOpenHashMap at, Heap heap, long cell, float seconds, long toward, float step, int fall) {
        if (seconds > HORIZON_S || seconds >= at.get(cell)) return;
        at.put(cell, seconds);
        heap.push(cell, seconds + ahead(cell, toward, step, fall));
    }

    /** Where one step this way ends: level, a block up, or down as far as the creature falls; NONE when none. */
    static long stepTo(Footprint room, long from, int dx, int dz, int fall) {
        long side = BlockPos.offset(from, dx, 0, dz);
        if (room.open(side)) {
            if (room.stands(side)) return side;
            for (int down = 1; down <= fall + 1; down++) {
                long below = BlockPos.offset(side, 0, -down, 0);
                if (!room.open(below)) return NONE;
                if (room.stands(below)) return below;
            }
            return NONE;
        }
        long up = BlockPos.offset(side, 0, 1, 0);
        return room.open(up) && room.open(BlockPos.offset(from, 0, 1, 0)) && room.stands(up) ? up : NONE;
    }

    private static boolean wallBeside(Blocks blocks, long cell, int width) {
        for (int[] dir : DIRS) {
            if (dir[0] != 0 && dir[1] != 0) continue;
            for (int i = 1; i <= 1 + width / 2; i++) {
                if (blocks.solid(BlockPos.offset(cell, dir[0] * i, 0, dir[1] * i))) return true;
            }
        }
        return false;
    }

    /** A binary heap of cells by seconds, with no boxing. */
    private static final class Heap {
        long[] cells = new long[256];
        float[] seconds = new float[256];
        int size;

        void push(long cell, float at) {
            if (size == cells.length) {
                cells = java.util.Arrays.copyOf(cells, size * 2);
                seconds = java.util.Arrays.copyOf(seconds, size * 2);
            }
            int i = size++;
            while (i > 0) {
                int parent = (i - 1) >>> 1;
                if (seconds[parent] <= at) break;
                cells[i] = cells[parent];
                seconds[i] = seconds[parent];
                i = parent;
            }
            cells[i] = cell;
            seconds[i] = at;
        }

        float topSeconds() {
            return seconds[0];
        }

        long pop() {
            long top = cells[0];
            long cell = cells[--size];
            float at = seconds[size];
            int i = 0;
            while (true) {
                int child = 2 * i + 1;
                if (child >= size) break;
                if (child + 1 < size && seconds[child + 1] < seconds[child]) child++;
                if (seconds[child] >= at) break;
                cells[i] = cells[child];
                seconds[i] = seconds[child];
                i = child;
            }
            if (size > 0) {
                cells[i] = cell;
                seconds[i] = at;
            }
            return top;
        }
    }

    // ---- Threats to a player standing in a cell ----

    /** One way one source can hurt the Body in a cell. */
    record Source(String id, String name, String way, double earliestS, double health, double healthInHorizon,
                  String via, BlockPos from, String why, BlockPos fallCell, String rangedType, ImpactFall impactFall) {
        Source(String id, String name, String way, double earliestS, double health, double healthInHorizon,
               String via, BlockPos from, String why, BlockPos fallCell, String rangedType) {
            this(id, name, way, earliestS, health, healthInHorizon, via, from, why, fallCell, rangedType, null);
        }

        Source(String id, String name, String way, double earliestS, double health, double healthInHorizon,
               String via, BlockPos from, String why) {
            this(id, name, way, earliestS, health, healthInHorizon, via, from, why, null, null);
        }

        /** The same source, its blow able to push the Body over this lethal drop. */
        Source falling(BlockPos cell) {
            return new Source(id, name, way, earliestS, health, healthInHorizon, via, from, why, cell, rangedType, impactFall);
        }

        double landingCost(Player player) {
            return impactFall == null ? 0.0 : impactFall.cost(player);
        }

        JsonObject fact() {
            JsonObject fact = new JsonObject();
            fact.addProperty("id", id);
            fact.addProperty("name", name);
            fact.addProperty("way", way);
            if (rangedType != null) fact.addProperty("ranged_type", rangedType);
            if (Double.isFinite(earliestS)) fact.addProperty("earliest_s", round(earliestS));
            else fact.add("earliest_s", JsonNull.INSTANCE);
            fact.addProperty("health", round(health));
            fact.addProperty("via", via);
            if (from != null) fact.add("from_cell", xyz(from));
            if (why != null) fact.addProperty("why", why);
            if (impactFall != null) impactFall.addTo(fact);
            if (fallCell != null) {
                fact.addProperty("may_fall", true);
                fact.add("fall_cell", xyz(fallCell));
            }
            return fact;
        }
    }

    /** Everything that can hurt the Body in one cell within the horizon. */
    record Cell(BlockPos cell, List<Source> sources, double horizonS) {
        // A possible step into space is distinct from a blow toward that edge.
        boolean pushOverDrop() {
            for (Source source : sources) {
                if ("drop".equals(source.way()) && "push".equals(source.via())
                        && source.earliestS() <= horizonS) return true;
            }
            return false;
        }

        double earliestS() {
            double best = Double.POSITIVE_INFINITY;
            for (Source source : sources) best = Math.min(best, source.earliestS());
            return best;
        }

        double healthInHorizon() {
            return healthInHorizon(true);
        }

        // A range bound remains part of the exposure report. It cannot by
        // itself authorize another leg beyond the chosen escape point.
        double healthInHorizon(boolean includeUnconfirmedShots) {
            double sum = 0.0;
            for (Source source : sources) {
                if (!Double.isFinite(source.earliestS())) continue;
                if (!includeUnconfirmedShots && "shot".equals(source.way())
                        && ("line".equals(source.via()) || "unwalked".equals(source.via())
                            || "sight_unchecked".equals(source.why()))) continue;
                sum += source.healthInHorizon();
            }
            return sum;
        }

        String stopExtension(double maxDamage) {
            if (healthInHorizon() <= maxDamage) return "away";
            return healthInHorizon(false) <= maxDamage ? "firing_line_unconfirmed" : null;
        }

        JsonObject fact() {
            JsonObject fact = new JsonObject();
            fact.add("cell", xyz(cell));
            JsonArray list = new JsonArray();
            for (Source source : sources) list.add(source.fact());
            fact.add("sources", list);
            double earliest = earliestS();
            if (Double.isFinite(earliest)) fact.addProperty("earliest_s", round(earliest));
            else fact.add("earliest_s", JsonNull.INSTANCE);
            fact.addProperty("health_in_horizon", round(healthInHorizon()));
            fact.addProperty("horizon_s", horizonS);
            return fact;
        }
    }

    /** A cell a creature cannot stand in with the walls laid: the cell or the one above it walled. */
    private static boolean walled(BlockPos stand, LongOpenHashSet closed) {
        return closed != null && (closed.contains(stand.asLong()) || closed.contains(stand.above().asLong()));
    }

    /** Who can hurt the Body standing in this cell within the horizon, with these cells taken as solid (a seal). */
    static Cell at(Minecraft client, Table table, BlockPos cell, double horizon, List<BlockPos> walls) {
        return at(client, table, cell, horizon, walls, true);
    }

    /** As above; enclosed: the walls shut the Body in, so no creature stands in its cell or the one above. */
    static Cell at(Minecraft client, Table table, BlockPos cell, double horizon, List<BlockPos> walls, boolean enclosed) {
        Level level = client.level;
        Player player = client.player;
        LongOpenHashSet blocked = null;
        if (walls != null && !walls.isEmpty()) {
            blocked = new LongOpenHashSet();
            for (BlockPos wall : walls) blocked.add(wall.asLong());
        }
        // Only hypothetical destinations use the cell centre. A partial step can
        // change which side of cover the Body occupies or whether a blast kills.
        boolean here = cell.equals(player.blockPosition());
        Vec3 feet = here ? player.position() : Vec3.atBottomCenterOf(cell);
        AABB box = here ? player.getBoundingBox() : player.getDimensions(player.getPose()).makeBoundingBox(feet);
        Vec3 eye = here ? player.getEyePosition() : feet.add(0.0, player.getEyeHeight(), 0.0);
        // Where no creature can stand with the walls laid: the walls and the cells they close in.
        LongOpenHashSet closed = null;
        if (blocked != null) {
            closed = new LongOpenHashSet(blocked);
            if (enclosed) {
                closed.add(cell.asLong());
                closed.add(cell.above().asLong());
            }
        }
        List<Source> sources = new ArrayList<>();
        LongOpenHashSet pocket = pocket(client, cell, blocked);
        // Walls only ever keep a creature out longer, so its open walk stands
        // as the earliest it can be anywhere; it cannot stand in a wall, nor
        // see or strike through one.
        for (Walk walk : table.walks) {
            Entity source = walk.source;
            if (!source.isAlive()) continue;
            if ("direct".equals(walk.way)) {
                shot(client, walk, eye, horizon, blocked, closed, pocket, sources);
                continue;
            }
            parts(client, walk, box, horizon, sources);
            // A straight line knows no walls, nor does the bound of a walk cut short: from outside a pocket the
            // blocks shut, none comes in or sees in; a blast already swelling goes through them.
            boolean shutOut = walk.cut() && pocket != null && !pocket.contains(BlockPos.containing(walk.position).asLong());
            // At contact a dual-mode attacker uses a blow instead of
            // starting a volley. The two attacks share a single timer.
            double contact = Mobs.contactRange(source);
            if (!shutOut && contact > 0.0) {
                if (contactBlow(source.distanceToSqr(feet), contact)
                        && sees(client, source.getEyePosition(), eye, blocked)) {
                    addBlows(client, source, 0.0, horizon, "here", source.blockPosition(), sources);
                } else {
                    shot(client, walk, eye, horizon, blocked, closed, pocket, sources);
                }
                continue;
            }
            if (!shutOut) melee(client, walk, cell, box, eye, horizon, blocked, closed, sources);
            if (!shutOut || Mobs.swelling(source)) blast(client, walk, feet, box, eye, horizon, blocked, closed, sources);
            if (!shutOut) shot(client, walk, eye, horizon, blocked, closed, pocket, sources);
        }
        flight(client, box, here ? FLIGHT_RADIUS : RADIUS, horizon, blocked, sources);
        place(client, cell, horizon, sources);
        drowning(client, cell, horizon, sources);
        drop(client, cell, sources);
        sources.sort(Comparator.comparingDouble(Source::earliestS));
        return new Cell(cell, List.copyOf(sources), horizon);
    }

    /** One prediction for the action sample and the reflex. Test cover up to the predicted
     * contact point, not a different ray to the centre of the target cell. */
    static Mobs.Flight incoming(Minecraft client, Entity shot, AABB box, double horizon, LongOpenHashSet blocked) {
        Mobs.Flight flight = Mobs.flight(shot, box, horizon, client.level.getDifficulty());
        if (flight == null || flight.inS() > horizon) return null;
        return sees(client, Mobs.flightOrigin(shot), flight.intercept(), blocked) ? flight : null;
    }

    private static boolean closePass(Minecraft client, Entity shot, AABB box) {
        // Observe near passes locally. Use the same occlusion and projectile
        // physics as a hit, and ignore shots moving away or stuck in a wall.
        Vec3 toward = box.getCenter().subtract(shot.position());
        if (toward.lengthSqr() > 16 * 16 || toward.dot(shot.getDeltaMovement()) <= 0) return false;
        double margin = shot instanceof LargeFireball ? 2.0 : client.player.getBbWidth();
        return incoming(client, shot, box.inflate(margin), 1.0, null) != null;
    }

    private static void flight(Minecraft client, AABB box, int radius, double horizon, LongOpenHashSet blocked,
                               List<Source> into) {
        Player player = client.player;
        for (Entity shot : client.level.getEntities(player, box.inflate(radius),
                entity -> entity instanceof net.minecraft.world.entity.projectile.Projectile)) {
            Entity owner = ((net.minecraft.world.entity.projectile.Projectile) shot).getOwner();
            if (owner == player) continue;
            Mobs.Flight flight = incoming(client, shot, box, horizon, blocked);
            // A shot through the space we just vacated is evidence of
            // combat, not a predicted hit. Never add it to the damage table.
            if (blocked == null && radius == FLIGHT_RADIUS && owner instanceof Mob
                    && (flight != null || closePass(client, shot, box))) {
                MineBotClientBody.noteIncoming((net.minecraft.world.entity.projectile.Projectile) shot);
            }
            if (flight == null) continue;
            boolean known = Double.isFinite(flight.hurt());
            double health = known ? afterArmour(client, flight.hurt(), client.level.damageSources().generic(), "shot") : 0.0;
            String why = (owner == null ? "" : "shot by " + name(owner)) + (known ? "" : (owner == null ? "" : ", ") + "health_unknown");
            into.add(new Source(shot.getStringUUID(), name(shot), "shot", flight.inS(), health, health, "flight",
                shot.blockPosition(), why.isEmpty() ? null : why, null, name(shot),
                // A missing shooter can leave direct damage unknown while the knockback is still visible.
                blocked == null ? impactFall(client, shot, box, flight) : null));
        }
    }

    /** One possible landing. A liquid or the void is a destination, never invented fall damage. */
    record ImpactFall(BlockPos feet, double damage, String hazard) {
        double cost(Player player) {
            // As for a step over the same drop (Hazards.lethalBelow). Only a movement cost.
            return hazard == null ? damage : player.getHealth() + player.getAbsorptionAmount();
        }

        void addTo(JsonObject fact) {
            if (feet != null) fact.add("projected_landing", xyz(feet));
            if (hazard != null) fact.addProperty("projected_landing_in", hazard);
            else fact.addProperty("projected_fall_damage", round(damage));
        }
    }

    /** Fireballs accelerate along a straight line. ProjectileUtil expands
     * the victim's box by the projectile's age at contact, up to 0.3. */
    static Vec3 fireballContact(AABB box, Vec3 start, Vec3 velocity, double age) {
        AABB contact = Mobs.projectileTarget(box, age);
        if (contact.contains(start)) return start;
        Vec3 end = start.add(velocity.normalize().scale(start.distanceTo(box.getCenter()) + box.getSize()));
        return contact.clip(start, end).orElse(null);
    }

    /**
     * Direct contact with a flying explosive. Model a default power-one large fireball (custom power
     * is not synced), the direct hit's knockback, then the visible part of the explosion. Only count
     * a drop through loaded terrain below this stance. A possible shot, an edge beside the player or a
     * line that only grazes our wider projectile envelope does not establish that landing.
     */
    static ImpactFall impactFall(Minecraft client, Entity shot, AABB box, Mobs.Flight flight) {
        Player player = client.player;
        if (!(shot instanceof LargeFireball) || player.getAbilities().flying
            || player.isInLiquid() || player.hasEffect(MobEffects.SLOW_FALLING)) return null;
        boolean actual = box.equals(player.getBoundingBox());
        boolean airborne = !player.onGround();
        // A jump away from fire does not remove the threat. Never transfer
        // the player's airborne momentum to a hypothetical escape cell.
        if (airborne && (!actual || player.isFallFlying() || player.isPassenger() || player.onClimbable())) return null;
        Vec3 feet = box.getBottomCenter();
        BlockPos below = BlockPos.containing(feet).below();
        if (!Hazards.loaded(client.level, below)) return null;
        BlockState floor = client.level.getBlockState(below);
        if (!airborne && floor.getCollisionShape(client.level, below).isEmpty()) return null;
        Vec3 direction = shot.getDeltaMovement().normalize();
        Vec3 start = shot.position();
        Vec3 centre = fireballContact(box, start, shot.getDeltaMovement(), shot.tickCount + flight.inS() * 20.0);
        if (centre == null || !sees(client, start, centre, null)) return null;
        Vec3 horizontal = direction.multiply(1.0, 0.0, 1.0);
        if (horizontal.lengthSqr() < 1.0e-6) return null;
        double push = 0.4 * (1.0 - player.getAttributeValue(Attributes.KNOCKBACK_RESISTANCE));
        double blast = Math.max(0.0, 1.0 - centre.distanceTo(feet) / 2.0) * seenPercent(client, centre, box, null)
            * (1.0 - player.getAttributeValue(Attributes.EXPLOSION_KNOCKBACK_RESISTANCE));
        // The server's velocity already includes a tick of ground drag and gravity. Depending
        // on packet timing, the client can also take a step with just the explosion impulse
        // before the motion packet replaces its velocity. Both timings occur in play.
        Vec3 prior = actual ? player.getDeltaMovement()
            : new Vec3(0, -player.getGravity() * 0.98, 0);
        Vec3 kick = feet.add(0.0, player.getEyeHeight(), 0.0).subtract(centre).normalize().scale(blast);
        Vec3 impulse = impactVelocity(prior, horizontal, push, kick, airborne);
        double friction = airborne ? 1.0 : floor.getBlock().getFriction();
        Vec3 launch = impulse.subtract(0.0, player.getGravity(), 0.0).multiply(0.91 * friction, 0.98, 0.91 * friction);
        ImpactFall sameTick = impactFallOn(client, below, Hazards.landing(player, box, launch, friction));
        Vec3 first = Entity.collideBoundingBox(player, prior.add(kick), box, client.level, List.of());
        if (first.y <= 0.0) return sameTick;
        ImpactFall nextTick = impactFallOn(client, below, Hazards.landing(player, box.move(first), launch, 1.0));
        return nextTick != null && (sameTick == null || nextTick.cost(player) >= sameTick.cost(player)) ? nextTick : sameTick;
    }

    static Vec3 impactVelocity(Vec3 prior, Vec3 horizontal, double push, Vec3 kick, boolean airborne) {
        Vec3 hit = prior.scale(0.5).add(horizontal.normalize().scale(push));
        // LivingEntity.knockback only lifts a grounded player. In midair the
        // vertical motion survives the direct hit, then the blast adds its kick.
        return new Vec3(hit.x, airborne ? prior.y : Math.min(0.4, hit.y + push), hit.z).add(kick);
    }

    /** Actual airborne player, including the distance already fallen. Unknown terrain is not a safe alternative. */
    static double fallCost(Minecraft client, Vec3 input) {
        var player = client.player;
        Hazards.Landing landing = Hazards.landing(player, player.getBoundingBox(), player.getDeltaMovement(), 1.0, input);
        return fallCost(client, landing);
    }

    static double fallCost(Minecraft client, Hazards.Landing landing) {
        var player = client.player;
        if (landing == null) return Double.NaN;
        var full = new Hazards.Landing(landing.cell(), landing.fluid(), landing.drop() + player.fallDistance);
        ImpactFall fall = impactFallOn(client, player.blockPosition().above(), full);
        return fall == null ? 0.0 : fall.cost(player);
    }

    private static ImpactFall impactFallOn(Minecraft client, BlockPos below, Hazards.Landing landing) {
        var player = client.player;
        if (landing == null || landing.water()) return null;
        if (landing.intoVoid()) return new ImpactFall(null, 0, "void");
        if (landing.cell().getY() >= below.getY() || !Hazards.loaded(client.level, landing.cell())) return null;
        if (landing.burningFluid()) {
            return player.hasEffect(MobEffects.FIRE_RESISTANCE) ? null : new ImpactFall(landing.cell(), 0, landing.fluid());
        }
        BlockState ground = client.level.getBlockState(landing.cell());
        if (ground.is(net.minecraft.world.level.block.Blocks.SLIME_BLOCK) && !player.isSuppressingBounce()) return null;
        double raw = Hazards.fallDamage(ground, landing.drop(), player.getAttributeValue(Attributes.SAFE_FALL_DISTANCE),
            player.getAttributeValue(Attributes.FALL_DAMAGE_MULTIPLIER));
        if (raw <= 0) return null;
        var resistance = player.getEffect(MobEffects.RESISTANCE);
        if (resistance != null) raw *= Math.max(0.0, 1.0 - 0.2 * (1 + resistance.getAmplifier()));
        double damage = CombatRules.getDamageAfterMagicAbsorb((float) raw, protection(client, "fall"));
        return damage > 0.0 ? new ImpactFall(landing.cell().above(), damage, null) : null;
    }

    private static void melee(Minecraft client, Walk walk, BlockPos cell, AABB box, Vec3 eye, double horizon,
                              LongOpenHashSet blocked, LongOpenHashSet closed, List<Source> into) {
        Entity source = walk.source;
        double reach = Mobs.reach(source, client.player);
        if (reach <= 0.0) return;
        float best = Float.POSITIVE_INFINITY;
        BlockPos from = null;
        if (walk.at == null) {
            if (source.isPassenger() && source instanceof Mob rider && cell.equals(client.player.blockPosition())
                    && rider.isWithinMeleeAttackRange(client.player) && sees(client, source.getEyePosition(), eye, blocked)) {
                addBlows(client, source, 0.0, horizon, "here", source.blockPosition(), into);
                return;
            }
            best = walk.line(Vec3.atBottomCenterOf(cell), reach);
        } else {
            int r = (int) Math.ceil(reach);
            double height = source.getBbHeight();
            List<BlockPos> within = new ArrayList<>();
            for (int dy = -(int) Math.ceil(height); dy <= (int) Math.ceil(box.getYsize()); dy++) {
                // Its box and the Body's must overlap in height for the blow to land.
                if (dy + height <= 0.0 || dy >= box.getYsize()) continue;
                for (int dx = -r; dx <= r; dx++) {
                    for (int dz = -r; dz <= r; dz++) {
                        if (dx * dx + dz * dz > reach * reach) continue;
                        BlockPos stand = cell.offset(dx, dy, dz);
                        if (walk.at(stand) <= horizon && !walled(stand, closed)) within.add(stand);
                    }
                }
            }
            within.sort(Comparator.comparingDouble(walk::at));
            for (BlockPos stand : within) {
                Vec3 its = Vec3.atBottomCenterOf(stand).add(0.0, source.getEyeHeight(), 0.0);
                if (!sees(client, its, eye, blocked)) continue;
                best = walk.at(stand);
                from = stand;
                break;
            }
        }
        if (best > horizon) return;
        addBlows(client, source, best, horizon, walk.at == null ? walk.via : walk.viaAt(from), from, into);
    }

    static boolean contactBlow(double distanceSquared, double reach) {
        return distanceSquared < reach * reach;
    }

    private static void addBlows(Minecraft client, Entity source, double best, double horizon,
                                 String via, BlockPos from, List<Source> into) {
        double blow = Mobs.blow(source, client.level.getDifficulty());
        if (blow <= 0.0) return;
        double health = afterArmour(client, blow, client.level.damageSources().generic(), "melee");
        double interval = Mobs.strikeIntervalS(source);
        int strikes = interval > 0.0 ? 1 + (int) Math.floor((horizon - best) / interval) : 1;
        into.add(new Source(source.getStringUUID(), name(source), "melee", best, health, health * strikes,
            via, from, null));
    }

    private static void blast(Minecraft client, Walk walk, Vec3 feet, AABB box, Vec3 eye, double horizon,
                              LongOpenHashSet blocked, LongOpenHashSet closed, List<Source> into) {
        Entity source = walk.source;
        Mobs.Blast blast = Mobs.blast(source);
        if (blast == null) return;
        double earliest = Double.POSITIVE_INFINITY;
        Vec3 centre = null;
        BlockPos from = null;
        String why = null;
        // The worst blast of the stands it can walk to, when the walk says them (NaN: the blast at centre).
        double blastHealth = Double.NaN;
        if (Mobs.swelling(source)) {
            // Swelling already: it blows where it stands once its fuse runs out.
            earliest = blast.fuseLeftS();
            centre = source.position();
            from = source.blockPosition();
        } else if (walk.at == null) {
            float t = walk.line(feet, blast.swellsWithin());
            if (t <= horizon) {
                earliest = t + blast.fuseLeftS();
                centre = feet;
            }
        } else {
            double within2 = blast.swellsWithin() * blast.swellsWithin();
            int r = (int) Math.ceil(blast.swellsWithin());
            List<BlockPos> within = new ArrayList<>();
            BlockPos cell = BlockPos.containing(feet);
            for (int dy = -r; dy <= r; dy++) {
                for (int dx = -r; dx <= r; dx++) {
                    for (int dz = -r; dz <= r; dz++) {
                        BlockPos stand = cell.offset(dx, dy, dz);
                        if (Vec3.atBottomCenterOf(stand).distanceToSqr(feet) > within2) continue;
                        if (walk.at(stand) <= horizon && !walled(stand, closed)) within.add(stand);
                    }
                }
            }
            within.sort(Comparator.comparingDouble(walk::at));
            boolean unseen = false;
            for (BlockPos stand : within) {
                Vec3 its = Vec3.atBottomCenterOf(stand).add(0.0, source.getEyeHeight(), 0.0);
                if (blast.needsSight() && !sees(client, its, eye, blocked)) {
                    unseen = true;
                    continue;
                }
                earliest = walk.at(stand) + blast.fuseLeftS();
                centre = Vec3.atBottomCenterOf(stand);
                from = stand;
                break;
            }
            if (centre != null) {
                // The second is the first stand it can blow from; the health the worst one: of every stand it can
                // reach in time and see the Body from, the blast that takes the most. Where along its walk it
                // swells is not seen, and it may well walk on to the Body's side before it blows. Nearest first:
                // the most a blast can take only falls with distance (blastBound), so the search ends there.
                within.sort(Comparator.comparingDouble(stand -> Vec3.atBottomCenterOf(stand).distanceToSqr(feet)));
                double worst = 0.0;
                for (BlockPos stand : within) {
                    Vec3 at = Vec3.atBottomCenterOf(stand);
                    if (blastBound(client, at, blast.power(), feet) <= worst) break;
                    if (blast.needsSight() && !sees(client, at.add(0.0, source.getEyeHeight(), 0.0), eye, blocked)) continue;
                    worst = Math.max(worst, blastDamage(client, at, blast.power(), feet, box, blocked));
                }
                blastHealth = worst;
            }
            // It can come near but never sees the Body there: it does not swell.
            if (centre == null && unseen) why = "no_sight";
        }
        if (centre == null) {
            if (why != null) {
                into.add(new Source(source.getStringUUID(), name(source), "blast", Double.POSITIVE_INFINITY, 0.0, 0.0,
                    walk.via, null, why));
            }
            return;
        }
        if (earliest > horizon) return;
        double damage = Double.isNaN(blastHealth) ? blastDamage(client, centre, blast.power(), feet, box, blocked) : blastHealth;
        double health = afterArmour(client, damage, client.level.damageSources().explosion(null, null), "blast");
        into.add(new Source(source.getStringUUID(), name(source), "blast", earliest, health, health,
            walk.at == null ? walk.via : walk.viaAt(from), from, null));
    }

    static boolean bodyRay(Minecraft client, Vec3 from, Vec3 eye, LongOpenHashSet blocked) {
        if (sees(client, from, eye, blocked)) return true;
        AABB box = client.player.getBoundingBox().move(eye.subtract(client.player.getEyePosition()));
        Vec3 mid = box.getCenter();
        if (sees(client, from, mid, blocked)
                || sees(client, from, new Vec3(mid.x, box.minY + .1, mid.z), blocked)
                || sees(client, from, new Vec3(mid.x, box.maxY - .1, mid.z), blocked)) return true;
        for (double x : new double[]{box.minX + .1, box.maxX - .1})
            for (double z : new double[]{box.minZ + .1, box.maxZ - .1})
                if (sees(client, from, new Vec3(x, mid.y, z), blocked)) return true;
        return false;
    }

    private static boolean directShot(Minecraft client, Mobs.Shots shots, Vec3 from, Vec3 eye, LongOpenHashSet blocked) {
        return from.distanceToSqr(eye) <= shots.range() * shots.range()
            && (!shots.needsSight() || bodyRay(client, from, eye, blocked));
    }

    /** The same direct shot as in shot(), with movers fixed for this search. No claim about future aim or flight. */
    static Escape.Lines directLines(Minecraft client, List<Mover> movers) {
        record Shooter(Vec3 from, Mobs.Shots shots) {}
        List<Shooter> shooters = new ArrayList<>();
        for (Mover mover : movers) {
            Mobs.Shots shots = Mobs.shoots(mover.source(), client.level.getDifficulty());
            if (shots != null) shooters.add(new Shooter(mover.source().getEyePosition(), shots));
        }
        if (shooters.isEmpty()) return Escape.NO_LINES;
        BlockPos start = client.player.blockPosition();
        Vec3 here = client.player.getEyePosition();
        double height = client.player.getEyeHeight();
        return cell -> {
            Vec3 eye = start.equals(new BlockPos(cell.x(), cell.y(), cell.z())) ? here
                : new Vec3(cell.x() + .5, cell.y() + height, cell.z() + .5);
            int lines = 0;
            for (Shooter shooter : shooters) {
                if (directShot(client, shooter.shots(), shooter.from(), eye, null)) lines++;
            }
            return lines;
        };
    }

    private static void shot(Minecraft client, Walk walk, Vec3 eye, double horizon, LongOpenHashSet blocked,
                             LongOpenHashSet closed, LongOpenHashSet pocket, List<Source> into) {
        Entity source = walk.source;
        Mobs.Shots shots = Mobs.shoots(source, client.level.getDifficulty());
        if (shots == null) return;
        double range2 = shots.range() * shots.range();
        double earliest = Double.POSITIVE_INFINITY;
        BlockPos from = null;
        String via = walk.via;
        boolean unchecked = false;
        Vec3 itsEye = source.getEyePosition();
        if (directShot(client, shots, itsEye, eye, blocked)) {
            earliest = 0.0;
            from = source.blockPosition();
            via = "here";
        } else if ("direct".equals(walk.way)) {
            // A recent flier can regain a line by drifting into range or rising over a lip.
            // Check the entire swept box and the new ray, including hypothetical cover.
            if (!Mobs.of(source).flies() || !MineBotClientBody.attackedBody(source)) return;
            double speed = Mobs.pace(source);
            if (!(speed > 0 && Double.isFinite(speed))) return;
            double gap = Math.max(0, itsEye.distanceTo(eye) - shots.range());
            if (gap > 8) return;
            for (int rise = 0; rise <= 3; rise++) {
                Vec3 raised = itsEye.add(0, rise, 0);
                Vec3 toward = eye.subtract(raised);
                Vec3 delta = toward.normalize().scale(Math.max(0, toward.length() - shots.range() + .01)).add(0, rise, 0);
                if (delta.length() < .01 || !client.level.noCollision(source, source.getBoundingBox().expandTowards(delta))) continue;
                if (!directShot(client, shots, itsEye.add(delta), eye, blocked)) continue;
                earliest = delta.length() / speed;
                from = BlockPos.containing(source.position().add(delta));
                via = "walk";
                break;
            }
        } else if (walk.at == null) {
            earliest = walk.line(eye, shots.range());
        } else {
            // The stands it reaches in time, within range, earliest first. Shut in a pocket, a stand outside it
            // sees in through no wall (sight and the pocket both stop at a solid block).
            List<BlockPos> stands = new ArrayList<>();
            for (long packed : walk.order) {
                BlockPos stand = BlockPos.of(packed);
                if (walk.at(stand) > horizon) break;
                if (walled(stand, closed) || (pocket != null && !pocket.contains(packed))) continue;
                Vec3 its = Vec3.atBottomCenterOf(stand).add(0.0, source.getEyeHeight(), 0.0);
                if (its.distanceToSqr(eye) <= range2) stands.add(stand);
            }
            int at = 0;
            if (shots.needsSight()) {
                Sighting sighting = sight(stands.size(), index -> sees(client,
                    Vec3.atBottomCenterOf(stands.get(index)).add(0.0, source.getEyeHeight(), 0.0), eye, blocked));
                at = sighting.seen() >= 0 ? sighting.seen() : sighting.unchecked();
                // The tries ran out with stands left unlooked from: the earliest of them counts as a stand it shoots from.
                if (sighting.seen() < 0 && at >= 0) unchecked = true;
            }
            if (at >= 0 && at < stands.size()) {
                earliest = walk.at(stands.get(at));
                from = stands.get(at);
                via = walk.viaAt(from);
            }
            // A walk cut short: a stand it did not get to may come within range sooner, by its bound, sight unlooked.
            float bounded = walk.bound(eye, shots.range());
            if (bounded < earliest) {
                earliest = bounded;
                from = null;
                via = "unwalked";
                unchecked = shots.needsSight();
            }
        }
        if (earliest > horizon) return;
        double health = afterArmour(client, shots.damage(), client.level.damageSources().generic(), "shot");
        int hits = Math.max(1, shots.volley()) * (shots.intervalS() > 0.0 ? 1 + (int) Math.floor((horizon - earliest) / shots.intervalS()) : 1);
        into.add(new Source(source.getStringUUID(), name(source), "shot", earliest, health, health * hits, via, from,
            unchecked ? "sight_unchecked" : null, null, shots.rangedType()));
    }

    /** Which stand a sight search ended at: the first looked from that sees, or the first not looked from when none did. */
    record Sighting(int seen, int unchecked) {}

    /**
     * Looks from at most SIGHT_TRIES of n stands, taken evenly over them in
     * the order they are reached, and spends what is left of the tries
     * going back over the gap before the first that sees, so the earliest
     * of them is found. seen is -1 when none looked from sees; unchecked is
     * then the earliest stand not looked from, or -1 when every stand was.
     */
    static Sighting sight(int n, java.util.function.IntPredicate sees) {
        int tries = Math.min(n, SIGHT_TRIES);
        int before = -1;
        int first = 0;
        for (int i = 0; i < tries; i++) {
            int index = (int) ((long) i * n / tries);
            if (sees.test(index)) {
                int seen = index;
                int spare = tries - i - 1;
                for (int back = before + 1; back < index && spare-- > 0; back++) {
                    if (sees.test(back)) {
                        seen = back;
                        break;
                    }
                }
                return new Sighting(seen, -1);
            }
            if (index == first) first++;
            before = index;
        }
        return new Sighting(-1, first < n ? first : -1);
    }

    /**
     * The open cells a Body in this cell is shut in with, its own two among
     * them, when the blocks close them off (nothing solid is passed, the
     * cells given taken as solid, the cells supposed taken away as open);
     * null when more than POCKET_CELLS are open to it, which is no pocket.
     * Only blocked is solid here: a caller that has cells closed must pass
     * its walls as blocked too.
     */
    private static LongOpenHashSet pocket(Minecraft client, BlockPos cell, LongOpenHashSet blocked) {
        long started = System.nanoTime();
        try {
            return pocketOf(client, cell, blocked);
        } finally {
            POCKET_NANOS.addAndGet(System.nanoTime() - started);
        }
    }

    /** Nanoseconds all pocket searches have taken; a sampling reads its share as the difference. */
    private static final java.util.concurrent.atomic.AtomicLong POCKET_NANOS = new java.util.concurrent.atomic.AtomicLong();

    static long pocketNanos() {
        return POCKET_NANOS.get();
    }

    private static LongOpenHashSet pocketOf(Minecraft client, BlockPos cell, LongOpenHashSet blocked) {
        Level level = client.level;
        LongOpenHashSet through = SEEN_THROUGH.get();
        LongOpenHashSet seen = new LongOpenHashSet();
        java.util.ArrayDeque<BlockPos> open = new java.util.ArrayDeque<>();
        for (BlockPos start : new BlockPos[] {cell, cell.above()}) {
            if (seen.add(start.asLong())) open.add(start);
        }
        while (!open.isEmpty()) {
            BlockPos at = open.poll();
            for (Direction side : Direction.values()) {
                BlockPos next = at.relative(side);
                long key = next.asLong();
                if (seen.contains(key) || (blocked != null && blocked.contains(key))) continue;
                boolean passes = (through != null && through.contains(key))
                    || (Hazards.loaded(level, next) && level.getBlockState(next).getCollisionShape(level, next).isEmpty());
                if (!passes) continue;
                seen.add(key);
                if (seen.size() > POCKET_CELLS) return null;
                open.add(next);
            }
        }
        return seen;
    }

    /** Open cells past which a Body is not shut in: a room, not a pocket. */
    private static final int POCKET_CELLS = 64;

    /**
     * The hit boxes of a creature made of parts that meet the Body's box in
     * this cell now (Mobs.partStrikeOn): they strike it right away, and again
     * each time a struck player can be hurt again, while the creature and the
     * Body stay where they are.
     */
    private static void parts(Minecraft client, Walk walk, AABB box, double horizon, List<Source> into) {
        double hurt = Mobs.partStrikeOn(walk.source, box, client.level.getDifficulty());
        if (hurt <= 0.0) return;
        double health = afterArmour(client, hurt, client.level.damageSources().generic(), "melee");
        int strikes = 1 + (int) Math.floor(horizon * 20.0 / Mobs.HURT_AGAIN_TICKS);
        into.add(new Source(walk.source.getStringUUID(), name(walk.source), "melee", 0.0, health, health * strikes, "here",
            walk.source.blockPosition(), null));
    }

    /**
     * A place that takes health: what the cell holds (Hazards) or a hurting
     * area over it. A Body with nothing under its feet comes down: the place
     * it lands in, a short fall below, hurts it once it is there.
     */
    private static void place(Minecraft client, BlockPos cell, double horizon, List<Source> into) {
        Level level = client.level;
        double fallS = 0.0;
        BlockPos landing = cell;
        for (int drop = 1; drop <= LANDING_DEPTH && level.getBlockState(landing.below()).getCollisionShape(level, landing.below()).isEmpty(); drop++) {
            landing = landing.below();
            fallS = fallSeconds(drop);
        }
        if (!level.getBlockState(landing.below()).getCollisionShape(level, landing.below()).isEmpty()) {
            float perSecondThere = Hazards.perSecondAt(level, landing);
            if (!landing.equals(cell) && (perSecondThere > 0.0f || MineBotClientBody.hurtsAt(client, Vec3.atBottomCenterOf(landing)))
                && Hazards.perSecondAt(level, cell) <= 0.0f && !MineBotClientBody.hurtsAt(client, Vec3.atBottomCenterOf(cell))) {
                placeSource(level, landing, fallS, perSecondThere, horizon, into);
                return;
            }
        }
        float perSecond = Hazards.perSecondAt(level, cell);
        if (perSecond <= 0.0f && !MineBotClientBody.hurtsAt(client, Vec3.atBottomCenterOf(cell))) return;
        placeSource(level, cell, 0.0, perSecond, horizon, into);
    }

    /** Air at or below which the Body is short of it under water: five seconds of it (the game spends one a tick). */
    static final int AIR_LOW = 100;

    /**
     * Drowning as the place's toll: with the head under water in this cell
     * and the Body's air low (AIR_LOW, or under half of full), the game takes
     * 2 health once the air has run 20 below empty and every second after.
     * Counted before the air is gone, so a Body short of air reads the water
     * as a place that harms it, while one diving on full lungs does not.
     */
    private static void drowning(Minecraft client, BlockPos cell, double horizon, List<Source> into) {
        Player player = client.player;
        if (player.getAbilities().invulnerable || net.minecraft.world.effect.MobEffectUtil.hasWaterBreathing(player)) return;
        int air = player.getAirSupply();
        if (air > AIR_LOW && air >= player.getMaxAirSupply() / 2) return;
        boolean under = cell.equals(player.blockPosition()) ? player.isEyeInFluid(FluidTags.WATER)
            : MineBotClientBody.waterOverHead(client, cell) > 0;
        if (!under) return;
        double earliestS = Math.max(0, air + 20) / 20.0;
        double hits = earliestS > horizon ? 0 : 1 + Math.floor(horizon - earliestS);
        into.add(new Source("drowning@" + cell.getX() + "," + cell.getY() + "," + cell.getZ(), "drowning", "place",
            earliestS, 2.0, 2.0 * hits, "here", cell, null));
    }

    /** How far down the Body's landing is looked for: a deeper fall is the drop's to say. */
    private static final int LANDING_DEPTH = 4;

    /** Seconds a player takes to fall this many blocks from rest (gravity 0.08 a tick, 0.98 drag). */
    static double fallSeconds(int blocks) {
        double fallen = 0.0, vy = 0.0;
        int ticks = 0;
        while (fallen < blocks && ticks < 200) {
            vy = (vy + 0.08) * 0.98;
            fallen += vy;
            ticks++;
        }
        return ticks / 20.0;
    }

    private static void placeSource(Level level, BlockPos cell, double earliestS, float perSecond, double horizon, List<Source> into) {
        String what = "hurting_area";
        for (BlockPos part : new BlockPos[] {cell, cell.above()}) {
            Hazards.PlaceHurt hurt = Hazards.inside(level.getBlockState(part));
            if (hurt != null) {
                what = hurt.what();
                break;
            }
        }
        // A hurting area with no figure of its own is said as hurting, its toll not known here.
        into.add(new Source("place@" + cell.getX() + "," + cell.getY() + "," + cell.getZ(), what, "place", earliestS,
            perSecond, perSecond * Math.max(0.0, horizon - earliestS), earliestS > 0.0 ? "landing" : "here", cell,
            perSecond > 0.0f ? null : "toll_unknown"));
    }

    /**
     * A fall that ends the life one step or one push away:
     * a cell beside this one the Body could stand in with nothing under it
     * but a lethal drop (Hazards.lethalBelow). A blow that pushes the Body
     * that way within its knockback says so (may_fall); the drop itself is
     * said as a source of its own, at the earliest such blow, or with no
     * time when only a step of the Body's own takes it there.
     */
    private static void drop(Minecraft client, BlockPos cell, List<Source> into) {
        Level level = client.level;
        Player player = client.player;
        float health = player.getHealth() + player.getAbsorptionAmount();
        BlockPos step = null;
        for (int[] dir : DIRS) {
            BlockPos beside = cell.offset(dir[0], 0, dir[1]);
            if (dropAt(level, beside, health)) {
                step = beside;
                break;
            }
        }
        double pushedAt = Double.POSITIVE_INFINITY;
        String pushedBy = null;
        BlockPos pushedOver = null;
        Vec3 centre = Vec3.atBottomCenterOf(cell);
        for (int i = 0; i < into.size(); i++) {
            Source source = into.get(i);
            if (source.from() == null || !Double.isFinite(source.earliestS()) || "place".equals(source.way())) continue;
            Entity pusher = sourceEntity(client, source);
            double push = pusher == null ? 0.0 : Mobs.knockback(pusher, pusher.position().distanceTo(centre));
            Vec3 away = centre.subtract(Vec3.atBottomCenterOf(source.from())).multiply(1.0, 0.0, 1.0);
            if (push <= 0.0 || away.lengthSqr() < 1.0e-6) continue;
            away = away.normalize();
            for (double off = 0.5; off <= push + 1.0e-6; off += 0.5) {
                Vec3 to = centre.add(away.scale(off));
                BlockPos over = BlockPos.containing(to.x, cell.getY(), to.z);
                if (over.equals(cell) || !dropAt(level, over, health)) continue;
                into.set(i, source.falling(over));
                if (source.earliestS() < pushedAt) {
                    pushedAt = source.earliestS();
                    pushedBy = source.name() + " " + source.way();
                    pushedOver = over;
                }
                break;
            }
        }
        if (pushedOver != null) {
            into.add(new Source("drop@" + pushedOver.getX() + "," + pushedOver.getY() + "," + pushedOver.getZ(), "fall", "drop",
                pushedAt, health, health, "push", pushedOver, "pushed by " + pushedBy, pushedOver, null));
        } else if (step != null) {
            into.add(new Source("drop@" + step.getX() + "," + step.getY() + "," + step.getZ(), "fall", "drop",
                Double.POSITIVE_INFINITY, health, 0.0, "step", step, "one step", step, null));
        }
    }

    /** A cell the Body could be in with nothing to stand on and a lethal fall under it. */
    static boolean dropAt(Level level, BlockPos cell, float health) {
        return dropAt(level, cell, health, Double.POSITIVE_INFINITY);
    }

    /** Retreat also compares footing. Keep the lethal-only reading for damage estimates. */
    static boolean dropAt(Level level, BlockPos cell, float health, double safeFall) {
        if (!Hazards.loaded(level, cell)) return false;
        if (!level.getBlockState(cell).getCollisionShape(level, cell).isEmpty()
            || !level.getBlockState(cell.above()).getCollisionShape(level, cell.above()).isEmpty()) return false;
        BlockPos below = cell.below();
        if (!level.getBlockState(below).getCollisionShape(level, below).isEmpty()) return false;
        if (Double.isFinite(safeFall) && level.getFluidState(cell).isEmpty()
            && Escape.unsupported(safeFall, depth -> {
                BlockPos at = cell.below(depth);
                BlockState state = level.getBlockState(at);
                return state.getFluidState().isEmpty() && state.getCollisionShape(level, at).isEmpty();
            })) return true;
        return Hazards.lethalBelow(level, cell, health);
    }

    private static Entity sourceEntity(Minecraft client, Source source) {
        for (Walk walk : latest.walks) if (walk.source.getStringUUID().equals(source.id())) return walk.source;
        return null;
    }

    // ---- the game's own figures for what reaches the Body ----

    /** ExplosionDamageCalculator.getEntityDamageAmount returns a float, before armour. */
    static float rawBlast(double impact, double diameter) {
        return (float) ((impact * impact + impact) / 2.0 * 7.0 * diameter + 1.0);
    }

    /**
     * The game's blast on a player (ServerExplosion.hurtEntities): within
     * twice its power, (impact² + impact) / 2 × 7 × 2·power + 1, impact being
     * (1 − distance / 2·power) × the share of the player's box the blast
     * sees, scaled for the difficulty as every blow that scales is.
     */
    static double blastDamage(Minecraft client, Vec3 centre, double power, Vec3 feet, AABB box, LongOpenHashSet blocked) {
        double diameter = power * 2.0;
        double off = feet.distanceTo(centre) / diameter;
        if (off > 1.0) return 0.0;
        double impact = (1.0 - off) * seenPercent(client, centre, box, blocked);
        return Mobs.scaled(rawBlast(impact, diameter), client.level.getDifficulty());
    }

    /** The most blastDamage can be at this centre: the whole box seen. */
    static double blastBound(Minecraft client, Vec3 centre, double power, Vec3 feet) {
        double diameter = power * 2.0;
        double off = feet.distanceTo(centre) / diameter;
        if (off > 1.0) return 0.0;
        double impact = 1.0 - off;
        return Mobs.scaled(rawBlast(impact, diameter), client.level.getDifficulty());
    }

    /** Conditional on destruction, with the current cover. Does not predict a fall after knockback. */
    static double destructionDamage(Minecraft client, Entity target, Vec3 feet) {
        double power = Mobs.of(target).destructionPower();
        if (power <= 0 || feet.distanceToSqr(target.position()) > 4 * power * power) return 0;
        var player = client.player;
        AABB box = player.getBoundingBox().move(feet.subtract(player.position()));
        double hit = blastDamage(client, target.position(), power, feet, box, null);
        return afterArmour(client, hit, client.level.damageSources().explosion(target, player), "blast");
    }

    static boolean withinBlastBudget(double damage, double health, double budget) {
        return Double.isNaN(budget) ? damage < health : damage <= budget;
    }

    /**
     * The share of a box a blast at this centre sees, sampled as the game does
     * (ServerExplosion.getSeenPercent), with these cells taken as solid.
     */
    static double seenPercent(Minecraft client, Vec3 centre, AABB box, LongOpenHashSet blocked) {
        double dx = 1.0 / ((box.maxX - box.minX) * 2.0 + 1.0);
        double dy = 1.0 / ((box.maxY - box.minY) * 2.0 + 1.0);
        double dz = 1.0 / ((box.maxZ - box.minZ) * 2.0 + 1.0);
        double ox = (1.0 - Math.floor(1.0 / dx) * dx) / 2.0;
        double oz = (1.0 - Math.floor(1.0 / dz) * dz) / 2.0;
        int seen = 0;
        int all = 0;
        for (double a = 0.0; a <= 1.0; a += dx) {
            for (double b = 0.0; b <= 1.0; b += dy) {
                for (double c = 0.0; c <= 1.0; c += dz) {
                    Vec3 point = new Vec3(Mth.lerp(a, box.minX, box.maxX) + ox, Mth.lerp(b, box.minY, box.maxY),
                        Mth.lerp(c, box.minZ, box.maxZ) + oz);
                    if (sees(client, point, centre, blocked)) seen++;
                    all++;
                }
            }
        }
        return all == 0 ? 0.0 : (double) seen / all;
    }

    /** What reaches the Body of a hit this large, this way, through the armour it wears and its enchantments (CombatRules). */
    static double afterArmour(Minecraft client, double damage, DamageSource kind, String way) {
        Player player = client.player;
        double through = CombatRules.getDamageAfterAbsorb(player, (float) damage, kind,
            (float) player.getArmorValue(), (float) player.getAttributeValue(Attributes.ARMOR_TOUGHNESS));
        var resistance = player.getEffect(MobEffects.RESISTANCE);
        if (resistance != null) through *= Math.max(0.0, 1.0 - 0.2 * (1 + resistance.getAmplifier()));
        return CombatRules.getDamageAfterMagicAbsorb((float) through, protection(client, way));
    }

    private static final EquipmentSlot[] WORN = {EquipmentSlot.HEAD, EquipmentSlot.CHEST, EquipmentSlot.LEGS, EquipmentSlot.FEET};

    /**
     * The points of protection the armour's enchantments give against one way
     * of hurting, as the game's enchantment data has them
     * (data/minecraft/enchantment: protection a point a level against every
     * hurt armour takes; blast and projectile protection two a level against
     * their own), at most 20 (CombatRules.getDamageAfterMagicAbsorb).
     */
    static float protection(Minecraft client, String way) {
        var enchantments = client.level.registryAccess().lookupOrThrow(Registries.ENCHANTMENT);
        int points = 0;
        for (EquipmentSlot slot : WORN) {
            ItemStack worn = client.player.getItemBySlot(slot);
            if (worn.isEmpty()) continue;
            points += level(enchantments, Enchantments.PROTECTION, worn);
            if (way.equals("blast")) points += 2 * level(enchantments, Enchantments.BLAST_PROTECTION, worn);
            if (way.equals("shot")) points += 2 * level(enchantments, Enchantments.PROJECTILE_PROTECTION, worn);
            if (way.equals("fall") && slot == EquipmentSlot.FEET) points += 3 * level(enchantments, Enchantments.FEATHER_FALLING, worn);
        }
        return Math.min(points, 20);
    }

    private static int level(HolderLookup.RegistryLookup<Enchantment> enchantments, ResourceKey<Enchantment> key, ItemStack stack) {
        return enchantments.get(key).map(holder -> EnchantmentHelper.getItemEnchantmentLevel(holder, stack)).orElse(0);
    }

    /** Nothing solid between two points, the cells given taken as solid. */
    static boolean sees(Minecraft client, Vec3 from, Vec3 to, LongOpenHashSet blocked) {
        LongOpenHashSet through = SEEN_THROUGH.get();
        Vec3 start = from;
        for (int pass = 0; ; pass++) {
            var hit = client.level.clip(new ClipContext(start, to, ClipContext.Block.COLLIDER, ClipContext.Fluid.NONE, client.player));
            if (hit.getType() == HitResult.Type.MISS) break;
            if (through == null || pass >= 16 || !through.contains(hit.getBlockPos().asLong())) return false;
            // A block supposed taken away: look on from where the line leaves it.
            var out = new AABB(hit.getBlockPos()).clip(to, start);
            if (out.isEmpty()) break;
            start = out.get().add(to.subtract(start).normalize().scale(1e-4));
        }
        if (blocked == null) return true;
        for (long packed : blocked) {
            if (new AABB(BlockPos.of(packed)).clip(from, to).isPresent()) return false;
        }
        return true;
    }

/**
     * A supposed change to the world: blocks laid, blocks
     * taken away, and time gone by before the Body stands there.
     */
    record Supposed(List<BlockPos> added, LongOpenHashSet removed, double elapsedS) {
        /**
         * Blocks taken away open ways the walks did not have, and blocks laid
         * shut ways they took (a creature walked into the Body's own cell
         * before the ring round it was laid): either way, walked again.
         */
        boolean changesWalks() {
            return (removed != null && !removed.isEmpty()) || (added != null && !added.isEmpty());
        }

        Supposed after(double seconds) {
            return new Supposed(added, removed, elapsedS + seconds);
        }
    }

    /** The blocks a supposed change takes away, which sight passes through; set only while one cell is answered. */
    private static final ThreadLocal<LongOpenHashSet> SEEN_THROUGH = new ThreadLocal<>();

    /** The walks again with the blocks taken away gone and the blocks laid standing; not published as the latest. */
    static Table walkSupposing(Minecraft client, Predicate<Entity> canTurnOnBody, Supposed supposed) {
        LongOpenHashSet added = new LongOpenHashSet();
        if (supposed.added() != null) for (BlockPos pos : supposed.added()) added.add(pos.asLong());
        return walkAll(client.level, client.level.getGameTime(), movers(client, canTurnOnBody),
            new Blocks(client.level, added.isEmpty() ? null : added, supposed.removed()));
    }

    /**
     * Who can hurt a Body standing in this cell once the supposed change is
     * made and its time has gone by: the walks (walked again by the caller
     * when blocks are taken away), sight through the blocks taken away, the
     * blocks laid as walls no creature stands in or sees through, every time
     * counted from when the Body stands there. Strikes before then are
     * counted too, so the health is never less. The walks look no further
     * than HORIZON_S from now; what lies past it is left out, and the caller
     * says by how much.
     */
    static Cell supposing(Minecraft client, Table table, BlockPos cell, double horizon, Supposed supposed) {
        double elapsed = Math.max(0.0, supposed.elapsedS());
        double within = Math.min(HORIZON_S, horizon + elapsed);
        Cell seen;
        SEEN_THROUGH.set(supposed.removed());
        try {
            seen = at(client, table, cell, within, supposed.added(), false);
        } finally {
            SEEN_THROUGH.remove();
        }
        List<Source> shifted = new ArrayList<>();
        for (Source source : seen.sources()) {
            double earliest = Double.isFinite(source.earliestS()) ? Math.max(0.0, source.earliestS() - elapsed) : source.earliestS();
            shifted.add(new Source(source.id(), source.name(), source.way(), earliest, source.health(), source.healthInHorizon(),
                source.via(), source.from(), source.why(), source.fallCell(), source.rangedType(), source.impactFall()));
        }
        return new Cell(cell, List.copyOf(shifted), horizon);
    }

    // ---- the facts the snapshot carries ----

    /** exposure_path: the path cells a source can reach by the time the Body walks into them. */
    static JsonElement pathFact(Minecraft client, Table table, PathExecutor executor, double horizon) {
        if (executor == null) return JsonNull.INSTANCE;
        Player player = client.player;
        List<BlockPos> positions = new ArrayList<>(executor.getPath().positions());
        int from = Math.max(0, executor.getPosition());
        double pace = Mobs.walkPace(player);
        JsonArray met = new JsonArray();
        double t = 0.0;
        Vec3 last = player.position();
        int looked = 0;
        for (int i = from; i < positions.size() && looked < MOST_CELLS; i++, looked++) {
            BlockPos cell = positions.get(i);
            t += last.distanceTo(Vec3.atBottomCenterOf(cell)) / pace;
            last = Vec3.atBottomCenterOf(cell);
            if (t > horizon) break;
            Cell exposed = at(client, table, cell, horizon, null);
            if (!(exposed.earliestS() <= t)) continue;
            JsonObject fact = exposed.fact();
            fact.addProperty("body_at_s", round(t));
            met.add(fact);
        }
        JsonObject fact = new JsonObject();
        fact.addProperty("cells_looked", looked);
        fact.add("met", met);
        return fact;
    }

    static String name(Entity entity) {
        return BuiltInRegistries.ENTITY_TYPE.getKey(entity.getType()).getPath();
    }

    static JsonArray xyz(BlockPos pos) {
        JsonArray array = new JsonArray();
        array.add(pos.getX());
        array.add(pos.getY());
        array.add(pos.getZ());
        return array;
    }

    static double round(double value) {
        return Math.round(value * 100.0) / 100.0;
    }
}
