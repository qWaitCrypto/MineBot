package dev.minebot.client.body;

import java.util.List;
import java.util.Map;
import java.util.function.Predicate;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.tags.BlockTags;
import net.minecraft.tags.FluidTags;
import net.minecraft.util.Mth;
import net.minecraft.world.effect.MobEffects;
import net.minecraft.world.entity.AreaEffectCloud;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.item.FallingBlockEntity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.CampfireBlock;
import net.minecraft.world.level.block.PointedDripstoneBlock;
import net.minecraft.world.level.block.state.properties.DripstoneThickness;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.material.FlowingFluid;
import net.minecraft.world.level.material.FluidState;
import net.minecraft.world.level.material.Fluids;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

/**
 * What a place does to a player in it, as data: the one table every place
 * check of the Body reads. Health a second is the game's own figure for a
 * player without armour or effects. Kinds of places are named only here.
 */
final class Hazards {
    private Hazards() {}

    // Same half-width and margin as the melee sprint check.
    static final double BODY_HAZARD_HALF_WIDTH = 0.35;

    /** A short straight stride can clip a harmful cell even when both endpoints
     * are dry. Ignore cells already overlapping the body so it can step out. */
    static boolean entersHarm(double x, double y, double z, double dx, double dz, Predicate<BlockPos> harmful) {
        double w = BODY_HAZARD_HALF_WIDTH;
        int samples = (int) Math.ceil(Math.hypot(dx, dz) / 0.3);
        for (int i = 1; i <= samples; i++) {
            double cx = x + dx * i / samples, cz = z + dz * i / samples;
            for (int bx = Mth.floor(cx - w); bx <= Mth.floor(cx + w); bx++) {
                for (int bz = Mth.floor(cz - w); bz <= Mth.floor(cz + w); bz++) {
                    if (bx >= Mth.floor(x - w) && bx <= Mth.floor(x + w)
                            && bz >= Mth.floor(z - w) && bz <= Mth.floor(z + w)) continue;
                    if (harmful.test(new BlockPos(bx, Mth.floor(y), bz))) return true;
                }
            }
        }
        return false;
    }

    /** A block or fluid that takes a player's health, and about how much a second. */
    record PlaceHurt(String what, float perSecond) {}

    record Burning(int ticks, boolean resistant) {}

    static Burning burning(Player player) {
        return player.isOnFire()
            ? new Burning(player.getRemainingFireTicks(), player.hasEffect(MobEffects.FIRE_RESISTANCE)) : null;
    }

    /** What hurts a player whose feet or head cell holds this, or null. */
    static PlaceHurt inside(BlockState state) {
        if (hurtingFluid(state.getFluidState())) return new PlaceHurt("lava", 8.0f);
        if (state.is(Blocks.SOUL_FIRE)) return new PlaceHurt("soul_fire", 4.0f);
        if (state.is(BlockTags.FIRE)) return new PlaceHurt("fire", 2.0f);
        if (CampfireBlock.isLitCampfire(state)) {
            boolean soul = state.is(Blocks.SOUL_CAMPFIRE);
            return new PlaceHurt(soul ? "soul_campfire" : "campfire", soul ? 4.0f : 2.0f);
        }
        if (state.is(Blocks.SWEET_BERRY_BUSH)) return new PlaceHurt("sweet_berry_bush", 2.0f);
        if (state.is(Blocks.WITHER_ROSE)) return new PlaceHurt("wither_rose", 0.5f);
        if (state.is(Blocks.POWDER_SNOW)) return new PlaceHurt("powder_snow", 0.5f);
        return null;
    }

    /** What hurts a player standing on this, or null. */
    static PlaceHurt underfoot(BlockState state) {
        if (state.is(Blocks.MAGMA_BLOCK)) return new PlaceHurt("magma_block", 2.0f);
        return null;
    }

    /**
     * About how much health a second the blocks where a player stands with
     * its feet in this cell take, the most of feet, head and floor; 0 when
     * none does (a lingering area's toll is not seen from outside).
     */
    static float perSecondAt(Level level, BlockPos feet) {
        float most = 0.0f;
        for (PlaceHurt hurt : new PlaceHurt[] {inside(level.getBlockState(feet)), inside(level.getBlockState(feet.above())),
                underfoot(level.getBlockState(feet.below()))}) {
            if (hurt != null) most = Math.max(most, hurt.perSecond());
        }
        return most;
    }

    private static final int FLOW_FORECAST_RADIUS = 8;
    private static Level forecastLevel;
    private static long forecastTick = Long.MIN_VALUE;
    private static BlockPos forecastCenter;
    private static Forecast forecastCells = new Forecast(Map.of(), 0.0f, 0);

    /**
     * Where a hurting fluid can reach among loaded cells, in game ticks from
     * now (0 where it is already), and the health a second it takes there:
     * possible arrival, not contact. The one model of fluid spread every
     * place check reads.
     */
    record Forecast(Map<BlockPos, Integer> arrival, float perSecond, int spreadTicks) {
        boolean isEmpty() {
            return arrival.isEmpty();
        }

        /** The earliest the fluid reaches the feet or head cell of a Body standing here; MAX_VALUE when it does not. */
        int arrivalTicks(BlockPos feet) {
            return Math.min(arrival.getOrDefault(feet, Integer.MAX_VALUE), arrival.getOrDefault(feet.above(), Integer.MAX_VALUE));
        }

        /** Feet can cross a block boundary while a shoulder still occupies the channel. */
        int arrivalTicks(AABB bounds) {
            int first = Integer.MAX_VALUE;
            if (!isEmpty()) {
                for (BlockPos cell : BlockPos.betweenClosed(bounds.deflate(1.0E-7))) {
                    first = Math.min(first, arrival.getOrDefault(cell, Integer.MAX_VALUE));
                }
            }
            return first;
        }

        /**
         * The health the fluid takes from a Body in this cell until leaveTicks
         * from now: its toll a second for the time it is there after the
         * fluid arrives, at least one hit (the game hurts every ten ticks)
         * when they meet at all; 0 when it arrives after the Body has left.
         */
        double damage(BlockPos feet, double leaveTicks) {
            int at = arrivalTicks(feet);
            if (at == Integer.MAX_VALUE || at > leaveTicks) return 0.0;
            return perSecond * Math.max(leaveTicks - at, 10.0) / 20.0;
        }

        /**
         * A step beside lava needs room for the player's width, particularly
         * on a turn, a jump, or a bridge. Walking above it on a full floor
         * needs no extra room. A forecast is a reason to prefer a wider route,
         * not evidence of damage or a ban on using the edge.
         */
        boolean narrow(BlockPos feet) {
            if (isEmpty()) return false;
            if (reaches(feet) || arrival.getOrDefault(feet.above(2), -1) == 0) return true;
            for (Direction side : Direction.Plane.HORIZONTAL) {
                if (arrivalTicks(feet.relative(side)) == 0) return true;
            }
            return false;
        }

        /** Only the next fluid update can reach a cell without an observable
         * advance first. A longer path through open cells may never start.
         * Recheck the front each tick, using this dimension's tick delay. */
        boolean imminent(int ticks) {
            return ticks != Integer.MAX_VALUE && ticks <= spreadTicks;
        }

        boolean imminent(BlockPos feet) {
            return imminent(arrivalTicks(feet));
        }

        /** Whether a Body standing here for good is reached within the forecast. */
        boolean reaches(BlockPos feet) {
            return arrivalTicks(feet) != Integer.MAX_VALUE;
        }
    }

    /**
     * A one-path snapshot of the forecast round center. The spread is the
     * game's own (FlowingFluid.spread): a step every getTickDelay ticks; a
     * cell that can fall falls and goes no other way; else it spreads
     * sideways, losing getDropOff of its amount (7 off a falling column),
     * none past amount 0, and only toward the nearest hole within
     * getSlopeFindDistance when there is one. Lava at rest has no open side
     * the game would send it to, so it reaches nothing new.
     */
    static synchronized Forecast flowForecast(Level level, BlockPos center) {
        long tick = level.getGameTime();
        if (level == forecastLevel && tick == forecastTick && center.equals(forecastCenter)) return forecastCells;
        int radius = FLOW_FORECAST_RADIUS;
        java.util.ArrayDeque<BlockPos> queue = new java.util.ArrayDeque<>();
        java.util.Map<BlockPos, Integer> arrival = new java.util.HashMap<>();
        java.util.Map<BlockPos, Integer> amount = new java.util.HashMap<>();
        int spacing = Integer.MAX_VALUE;
        int dropoff = 1;
        int slope = 1;
        float perSecond = 0.0f;
        java.util.Set<BlockPos> falling = new java.util.HashSet<>();
        java.util.Set<BlockPos> sources = new java.util.HashSet<>();
        for (int x = -radius; x <= radius; x++) for (int y = -radius; y <= radius; y++) for (int z = -radius; z <= radius; z++) {
            BlockPos at = center.offset(x, y, z);
            FluidState fluid = loaded(level, at) ? level.getFluidState(at) : null;
            if (fluid == null || !hurtingFluid(fluid) || !(fluid.getType() instanceof FlowingFluid flowing)) continue;
            spacing = Math.min(spacing, flowing.getTickDelay(level));
            var accessor = (dev.minebot.client.body.mixin.FlowingFluidAccessor) flowing;
            dropoff = Math.max(dropoff, accessor.minebot$dropOff(level));
            slope = Math.max(slope, accessor.minebot$slopeFindDistance(level));
            PlaceHurt hurt = inside(level.getBlockState(at));
            if (hurt != null) perSecond = Math.max(perSecond, hurt.perSecond());
            BlockPos key = at.immutable();
            arrival.put(key, 0);
            amount.put(key, fluid.isSource() ? 8 : fluid.getAmount());
            if (fluid.isSource()) sources.add(key);
            else if (fluid.getValue(FlowingFluid.FALLING)) falling.add(key);
            queue.add(key);
        }
        while (!queue.isEmpty()) {
            BlockPos from = queue.removeFirst();
            int ticks = arrival.get(from);
            int have = amount.get(from);
            if (ticks >= radius * spacing) continue;
            List<Direction> ways;
            int give;
            if (open(level, from.below())) {
                ways = List.of(Direction.DOWN);
                give = 8;
            } else if (hurtingFluid(level.getFluidState(from.below())) && !sources.contains(from)) {
                // Over its own kind only a source spreads sideways (FlowingFluid.isWaterHole).
                continue;
            } else {
                ways = sideways(level, from, slope);
                give = falling.contains(from) ? 7 : have - dropoff;
            }
            if (give <= 0) continue;
            for (Direction direction : ways) {
                BlockPos next = from.relative(direction);
                if (Math.abs(next.getX() - center.getX()) > radius || Math.abs(next.getY() - center.getY()) > radius
                    || Math.abs(next.getZ() - center.getZ()) > radius || !open(level, next)) continue;
                int nextAmount = give;
                int nextTicks = ticks + spacing;
                int known = arrival.getOrDefault(next, Integer.MAX_VALUE);
                if (nextTicks < known || nextAmount > amount.getOrDefault(next, 0)) {
                    BlockPos key = next.immutable();
                    arrival.put(key, Math.min(known, nextTicks));
                    amount.put(key, Math.max(nextAmount, amount.getOrDefault(key, 0)));
                    if (direction == Direction.DOWN) falling.add(key);
                    queue.addLast(key);
                }
            }
        }
        forecastLevel = level;
        forecastTick = tick;
        forecastCenter = center.immutable();
        forecastCells = new Forecast(Map.copyOf(arrival), perSecond, spacing);
        return forecastCells;
    }

    /** A flow can wash away a torch even though placing a block there would fail.
     * Use the spread rule for the hurting fluid, including containers and signs. */
    private static boolean open(Level level, BlockPos cell) {
        if (!loaded(level, cell)) return false;
        BlockState state = level.getBlockState(cell);
        return state.getFluidState().isEmpty()
            && dev.minebot.client.body.mixin.FlowingFluidAccessor.minebot$canHoldFluid(
                level, cell, state, Fluids.FLOWING_LAVA);
    }

    /** A cell the fluid passes through: open, or holding its own kind flowing (FlowingFluid.canPassThrough). */
    private static boolean passable(Level level, BlockPos cell) {
        if (open(level, cell)) return true;
        FluidState fluid = loaded(level, cell) ? level.getFluidState(cell) : null;
        return fluid != null && hurtingFluid(fluid) && !fluid.isSource();
    }

    /** A cell a fluid beside it would pour down through: an open cell or its own kind under it. */
    private static boolean hole(Level level, BlockPos cell) {
        return open(level, cell.below()) || hurtingFluid(level.getFluidState(cell.below()));
    }

    /**
     * The sides a fluid in this cell spreads to (FlowingFluid.getSpread): the
     * sides it passes nearest a hole within the slope distance, every one
     * when no hole is that near. A side already holding its flow still
     * draws the spread, so lava running into a hole keeps to it.
     */
    private static List<Direction> sideways(Level level, BlockPos from, int slope) {
        List<Direction> best = new java.util.ArrayList<>();
        int nearest = Integer.MAX_VALUE;
        for (Direction direction : Direction.Plane.HORIZONTAL) {
            BlockPos next = from.relative(direction);
            if (!passable(level, next)) continue;
            int distance = hole(level, next) ? 0 : slopeDistance(level, next, 1, direction.getOpposite(), slope);
            if (distance < nearest) {
                best.clear();
                nearest = distance;
            }
            if (distance == nearest) best.add(direction);
        }
        return best;
    }

    /** The game's getSlopeDistance: open steps from this cell to the nearest hole, 1000 when none within the slope distance. */
    private static int slopeDistance(Level level, BlockPos at, int depth, Direction from, int slope) {
        int nearest = 1000;
        for (Direction direction : Direction.Plane.HORIZONTAL) {
            if (direction == from) continue;
            BlockPos next = at.relative(direction);
            if (!passable(level, next)) continue;
            if (hole(level, next)) return depth;
            if (depth < slope) nearest = Math.min(nearest, slopeDistance(level, next, depth + 1, direction.getOpposite(), slope));
        }
        return nearest;
    }

    /** Contact with a hurting fluid, using the game's detection against the entity's hull. */
    static boolean inHurtingFluid(Entity entity) {
        return entity.isInLava();
    }

    // Drop sprint on the approach, before a jump adds momentum. The player
    // may already be over the landing when the path advances to the next step.
    static boolean lavaEdge(BlockPos feet, List<? extends BlockPos> path, int index, Predicate<BlockPos> lava) {
        if (besideLava(feet, lava)) return true;
        for (int i = index + 1; i < path.size() && i <= index + 2; i++) {
            if (besideLava(path.get(i), lava)) return true;
        }
        return false;
    }

    private static boolean besideLava(BlockPos feet, Predicate<BlockPos> lava) {
        for (Direction side : Direction.Plane.HORIZONTAL) {
            BlockPos beside = feet.relative(side);
            if (lava.test(beside) || lava.test(beside.above())) return true;
        }
        return false;
    }

    /** A fluid that hurts whoever it reaches. */
    static boolean hurtingFluid(FluidState fluid) {
        return fluid.is(FluidTags.LAVA);
    }

    /**
     * A hurting fluid in the cell, over it or beside it (below too when asked):
     * it flows into the cell once the block there is gone.
     */
    static boolean hurtingFluidAt(Level level, BlockPos pos, boolean withBelow) {
        if (hurtingFluid(level.getFluidState(pos))) return true;
        for (Direction side : Direction.values()) {
            if (side == Direction.DOWN && !withBelow) continue;
            if (hurtingFluid(level.getFluidState(pos.relative(side)))) return true;
        }
        return false;
    }

    /** A break can feed liquid down through the excavation. */
    static boolean opensIntoLiquid(Level level, BlockPos pos, boolean withBelow) {
        if (!level.getFluidState(pos.above()).isEmpty()) return true;
        for (Direction side : Direction.Plane.HORIZONTAL) {
            FluidState fluid = level.getFluidState(pos.relative(side));
            if (fluid.isEmpty()) continue;
            if (fluid.isSource() || !fluid.getValue(FlowingFluid.FALLING)) return true;
            BlockPos above = pos.relative(side).above();
            if (level.getFluidState(above).isEmpty() && level.getBlockState(above).getCollisionShape(level, above).isEmpty()) return true;
        }
        return false;
    }

    /** A bridge approach may be sideways or backwards with the eyes on a
     * support. Check the path's next step before committing to the edge. */
    static Vec3 approachCorner(AABB box, BlockPos next, java.util.function.Predicate<BlockPos> hurts) {
        Vec3 centre = box.getCenter();
        BlockPos delta = next.subtract(BlockPos.containing(centre.x, box.minY, centre.z));
        if (delta.getY() != 0 || Math.abs(delta.getX()) + Math.abs(delta.getZ()) != 1) return null;
        return clearCorner(box, Vec3.atLowerCornerOf(delta), hurts);
    }

    /** A path can be clear at every cell centre while a shoulder still
     * overlaps the previous column. Cross that seam before turning past a
     * hazardous side cell. Leave straight approaches and exits alone. */
    static Vec3 clearCorner(AABB box, Vec3 stride, java.util.function.Predicate<BlockPos> hurts) {
        Vec3 centre = box.getCenter();
        BlockPos lane = BlockPos.containing(centre.x, box.minY, centre.z);
        AABB swept = box.expandTowards(stride.x, 0, stride.z);
        for (BlockPos cell : BlockPos.betweenClosed(BlockPos.containing(swept.minX, box.minY, swept.minZ),
                BlockPos.containing(swept.maxX, box.minY, swept.maxZ))) {
            int x = cell.getX(), z = cell.getZ();
            if (lane.getX() == x || lane.getZ() == z) continue;
            boolean acrossX = box.minX < x + 1 && box.maxX > x;
            boolean acrossZ = box.minZ < z + 1 && box.maxZ > z;
            if (acrossX == acrossZ || !hurts.test(cell)) continue;
            return acrossX ? new Vec3(Math.signum(centre.x - x - 0.5), 0, 0)
                           : new Vec3(0, 0, Math.signum(centre.z - z - 0.5));
        }
        return null;
    }

    /** A player's body with its feet at this point. */
    static AABB body(Vec3 feet) {
        return new AABB(feet.x - 0.3, feet.y, feet.z - 0.3, feet.x + 0.3, feet.y + 1.8, feet.z + 0.3);
    }

    /**
     * Whether a lingering area covers a player's body with its feet here, as
     * the server judges it (its box and its radius), with a step's slack. Any
     * effect cloud counts: what it carries is not seen from outside.
     */
    static boolean areaOver(Level level, Vec3 feet) {
        AABB body = body(feet);
        for (AreaEffectCloud area : level.getEntitiesOfClass(AreaEffectCloud.class, body.inflate(1.0))) {
            if (area.getBoundingBox().inflate(0.3, 0.25, 0.3).intersects(body)
                && Math.hypot(area.getX() - feet.x, area.getZ() - feet.z) <= area.getRadius() + 0.3) return true;
        }
        return false;
    }

    /**
     * Whether a block is falling onto a player's body with its feet here: a
     * falling block over the body's column, up to 24 blocks up, not rising.
     * Whatever the block is, where it lands is a place to be out of.
     */
    static boolean fallingOver(Level level, Vec3 feet) {
        AABB column = new AABB(feet.x - 0.3, feet.y, feet.z - 0.3, feet.x + 0.3, feet.y + 24.0, feet.z + 0.3);
        for (FallingBlockEntity block : level.getEntitiesOfClass(FallingBlockEntity.class, column.inflate(0.5, 0.0, 0.5))) {
            if (block.getDeltaMovement().y <= 0.0 && block.getBoundingBox().inflate(0.1, 0.0, 0.1).minY >= feet.y + 0.5
                && block.getBoundingBox().inflate(0.1, 0.0, 0.1).intersects(column)) return true;
        }
        return false;
    }

    /** Whether a lingering area lies within its radius and a margin across, and three blocks up or down, of a point. */
    static boolean areaNear(Level level, double x, double y, double z, double margin) {
        AABB near = new AABB(x - margin, y - 3.0, z - margin, x + margin, y + 3.0, z + margin);
        for (AreaEffectCloud area : level.getEntitiesOfClass(AreaEffectCloud.class, near.inflate(16.0))) {
            if (Math.hypot(area.getX() - x, area.getZ() - z) <= area.getRadius() + margin
                && Math.abs(area.getY() - y) <= 3.0) return true;
        }
        return false;
    }

    /**
     * Whether stepping into this cell would end the life: nothing under it
     * down to the bottom of the world, or a fall onto what is there that
     * takes at least the health left (a fall into water or onto a soft
     * block takes none). A column the client has not loaded is unknown, not
     * a drop: its cells read as air down to the bottom of the world, and a
     * Body beside one was said to stand over the void.
     */
    /**
     * Whether the client holds this cell's chunk. Level.hasChunkAt does not
     * say so on the client: ClientLevel.hasChunk answers true for every
     * chunk, and an unloaded one reads as air. The chunk source knows.
     */
    static boolean loaded(Level level, BlockPos pos) {
        return loaded(level, pos.getX() >> 4, pos.getZ() >> 4);
    }

    static boolean loaded(Level level, int chunkX, int chunkZ) {
        return level.getChunkSource().hasChunk(chunkX, chunkZ);
    }

    // PointedDripstoneBlock.fallOn and LivingEntity.calculateFallDamage (26.1.2).
    static double fallDamage(BlockState ground, double drop, double safe, double multiplier) {
        if (ground.is(BlockTags.BEDS)) drop *= .5;
        if (ground.is(Blocks.HAY_BLOCK) || ground.is(Blocks.HONEY_BLOCK)) multiplier *= .2f;
        boolean spike = ground.is(Blocks.POINTED_DRIPSTONE)
            && ground.getValue(PointedDripstoneBlock.TIP_DIRECTION) == Direction.UP
            && ground.getValue(PointedDripstoneBlock.THICKNESS) == DripstoneThickness.TIP;
        double power = drop + (spike ? 2.5 : 0) + 1.0e-6 - safe;
        return Math.max(0, Math.floor(power * (spike ? 2 : 1) * multiplier));
    }

    static boolean lethalBelow(Level level, BlockPos cell, float health) {
        if (!loaded(level, cell)) return false;
        for (BlockPos at = cell.below(); at.getY() >= level.getMinY(); at = at.below()) {
            BlockState state = level.getBlockState(at);
            if (!state.getFluidState().isEmpty()) return hurtingFluid(state.getFluidState());
            if (state.getCollisionShape(level, at).isEmpty()) continue;
            if (state.is(Blocks.SLIME_BLOCK)) return false;
            int fall = cell.getY() - at.getY() - 1;
            return fallDamage(state, fall, 3, 1) >= health;
        }
        return true;
    }

    /**
     * Where a falling body comes down, by the game's own motion: its box
     * moved a tick at a time with its velocity, gravity and the air's drag
     * (LivingEntity.travel), against the world's collision shapes
     * (Entity.collideBoundingBox), to the block it lands on or the water or
     * lava it falls into (neither has a collision shape: read as passed
     * through, a fall into lava was said to land on the blackstone under
     * it). The cell is null when the body passes the bottom of the
     * world first (the void); the whole is null when its way runs over ground
     * not loaded or does not end within FLIGHT_TICKS. Drop is how far it
     * still falls, as fall damage counts it. Read straight below the feet
     * cell, a body stepping down a column at its side was said to fall past
     * the column, and a body a blow threw far off was said to land under the
     * spot where the blow found it.
     */
    record Landing(BlockPos cell, String fluid, double drop) {
        boolean intoVoid() {
            return cell == null;
        }

        boolean water() {
            return "water".equals(fluid);
        }

        boolean burningFluid() {
            return "lava".equals(fluid);
        }
    }

    static final int FLIGHT_TICKS = 600;

    static Landing landing(Entity body) {
        return landing(body, body.getBoundingBox(), body.getDeltaMovement(), 1.0);
    }

    /** Trace an impulse from a supported stance as well as motion already in the air. */
    static Landing landing(Entity body, AABB box, Vec3 motion, double launchFriction) {
        return landing(body, box, motion, launchFriction, null);
    }

    /** Also try ordinary forward input in the air, starting with the velocity already measured. */
    static Landing landing(Entity body, AABB box, Vec3 motion, double launchFriction, Vec3 input) {
        Level level = body.level();
        double gravity = body.getGravity();
        double drop = 0.0;
        double friction = launchFriction;
        for (int tick = 0; tick < FLIGHT_TICKS; tick++) {
            if (box.maxY < level.getMinY()) return new Landing(null, null, drop);
            if (!loaded(level, BlockPos.containing(box.getCenter()))) return null;
            if (input != null && input != Vec3.ZERO) motion = motion.add(input);
            Vec3 moved = Entity.collideBoundingBox(body, motion, box, level, List.of());
            BlockPos fluid = fluidIn(level, box.expandTowards(moved));
            if (fluid != null) {
                return new Landing(fluid, level.getFluidState(fluid).is(FluidTags.WATER) ? "water" : "lava",
                    drop + Math.max(0.0, box.minY - (fluid.getY() + 1.0)));
            }
            box = box.move(moved);
            if (moved.y < 0.0) drop -= moved.y;
            boolean touches = motion.y < 0.0 && moved.y > motion.y + 1.0e-7;
            double drag = 0.91 * friction;
            motion = new Vec3(moved.x != motion.x ? 0.0 : motion.x * drag,
                ((moved.y != motion.y ? 0.0 : motion.y) - gravity) * 0.98, moved.z != motion.z ? 0.0 : motion.z * drag);
            friction = 1.0;
            if (touches) {
                BlockPos floor = support(level, box);
                // Ordinary fall reports stop at first contact. A recovery input must also
                // leave the feet supported as the remaining speed decays on the floor.
                if (input == null || !sliding(motion)) return new Landing(floor, null, drop);
                input = Vec3.ZERO;
                friction = level.getBlockState(floor).getBlock().getFriction();
            }
        }
        return null;
    }

    /** The highest cell holding water or lava within the box. */
    private static BlockPos fluidIn(Level level, AABB box) {
        BlockPos found = null;
        for (BlockPos at : BlockPos.betweenClosed(Mth.floor(box.minX), Mth.floor(box.minY), Mth.floor(box.minZ),
                Mth.floor(box.maxX - 1.0e-7), Mth.floor(box.maxY - 1.0e-7), Mth.floor(box.maxZ - 1.0e-7))) {
            FluidState fluid = level.getFluidState(at);
            if ((fluid.is(FluidTags.WATER) || fluid.is(FluidTags.LAVA)) && (found == null || at.getY() > found.getY())) found = at.immutable();
        }
        return found;
    }

    /** The block a landed box stands on: of those under it, the one nearest its middle. */
    private static BlockPos support(Level level, AABB box) {
        int y = Mth.floor(box.minY - 1.0e-3);
        Vec3 centre = box.getCenter();
        BlockPos best = BlockPos.containing(centre.x, y, centre.z);
        double nearest = Double.POSITIVE_INFINITY;
        for (int x = Mth.floor(box.minX); x <= Mth.floor(box.maxX - 1.0e-7); x++) {
            for (int z = Mth.floor(box.minZ); z <= Mth.floor(box.maxZ - 1.0e-7); z++) {
                BlockPos cell = new BlockPos(x, y, z);
                if (level.getBlockState(cell).getCollisionShape(level, cell).isEmpty()) continue;
                double off = Math.hypot(x + 0.5 - centre.x, z + 0.5 - centre.z);
                if (off < nearest) {
                    nearest = off;
                    best = cell;
                }
            }
        }
        return best;
    }

    /**
     * Still moving across the ground on its own: the game zeroes a living
     * entity's horizontal motion below 0.003 a tick (LivingEntity.aiStep),
     * so anything at or above that is a slide still going on.
     */
    static boolean sliding(net.minecraft.world.entity.Entity entity) {
        return sliding(entity.getDeltaMovement());
    }

    static boolean sliding(Vec3 motion) {
        // LivingEntity.aiStep clears both horizontal components together for players.
        return motion.horizontalDistanceSqr() >= 9.0E-6;
    }

    /** The support under a coasting player's next footprint, down to
     * the step height used by the game's sneak control. */
    static AABB nextFooting(AABB box, Vec3 drift, double step) {
        return new AABB(box.minX + drift.x, box.minY - step, box.minZ + drift.z,
                        box.maxX + drift.x, box.minY, box.maxZ + drift.z);
    }

    /** The lingering areas within this box. */
    static List<AreaEffectCloud> areas(Level level, AABB box) {
        return level.getEntitiesOfClass(AreaEffectCloud.class, box);
    }
}
