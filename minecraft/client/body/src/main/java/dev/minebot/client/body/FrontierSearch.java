package dev.minebot.client.body;

import baritone.api.IBaritone;
import baritone.api.pathing.goals.Goal;
import baritone.api.pathing.goals.GoalNear;
import baritone.api.pathing.goals.GoalXZ;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import net.minecraft.client.multiplayer.ClientLevel;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.core.registries.Registries;
import net.minecraft.resources.Identifier;
import net.minecraft.tags.TagKey;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.levelgen.Heightmap;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.UUID;
import java.util.function.LongPredicate;

/**
 * One persistent search past the Body's perception: walk toward the nearest
 * unseen ground, look while walking, end on a match, the budget or no route.
 *
 * The coverage map is a set of cells, one per chunk column (16 x 16 blocks).
 * A cell is seen once its centre comes within sight while its chunk is loaded
 * on the client; seen cells from earlier searches arrive in the request. The
 * next frontier is the unseen cell with the lowest walking score: its distance,
 * a turn away from the Agent's direction (or from the current heading, at first
 * the way the Body faces), less what it gains away from where the search began,
 * and the Agent's biome and darkness hints where the client already knows that
 * ground. The gain makes a search walk out the way it goes, as a player leaving
 * a desert does, instead of sweeping the round of unseen ground about its start.
 * Robotics frontier exploration (Yamauchi 1997), cells instead of an
 * occupancy grid, with commitment: a chosen frontier is walked to until the
 * Body is near it, not dropped the moment it comes into sight (nearest-frontier
 * search that re-targets on sight swings from side to side). The heading a
 * search ends on comes back with the next request, so a search that goes on
 * does not turn back first. The walking budget is the distance gained from
 * where the search began, so a winding route does not spend it.
 */
final class FrontierSearch {
    static final int CELL = 16;
    static final String[] SECTORS = {"east", "southeast", "south", "southwest", "west", "northwest", "north", "northeast"};
    /** Frontiers given up in a row (no path, or no progress) before the search says it has no route. */
    static final int MAX_FAILURES = 8;
    /** Ticks between looks. */
    static final int LOOK_TICKS = 10;
    /** Ticks a frontier may go without 2 blocks of progress before it is given up. */
    static final int STALL_TICKS = 100;
    /** Blocks above and below the Body (and the column's surface) a cell's blocks are looked through. */
    static final int BLOCK_SPAN = 16;

    record Outcome(String status, String reason) {}

    record Match(String kind, String name, BlockPos pos, double distance, UUID id) {
        JsonObject json() {
            JsonObject out = new JsonObject();
            out.addProperty("kind", kind);
            if (id != null) out.addProperty("id", id.toString());
            out.addProperty("name", name);
            out.add("pos", coordinates(pos));
            out.addProperty("distance", Math.round(distance * 10) / 10.0);
            return out;
        }
    }

    private static JsonArray coordinates(BlockPos pos) {
        JsonArray at = new JsonArray();
        at.add(pos.getX()); at.add(pos.getY()); at.add(pos.getZ());
        return at;
    }

    private record Sighting(BlockPos pos, long whenMs) {}

    private final Set<String> blockNames = new HashSet<>();
    private final List<TagKey<Block>> blockTags = new ArrayList<>();
    private final Set<String> excludedIds;
    private final Set<String> entityNames = new HashSet<>();
    private final List<TagKey<EntityType<?>>> entityTags = new ArrayList<>();
    private final double sight;
    private final int hintSector;
    private final String space;
    private final List<String> biomes;
    private final boolean dark;
    private final double maxDistance;
    private final Set<Long> known = new HashSet<>();
    private final Set<Long> fresh = new LinkedHashSet<>();
    private final Set<Long> blocked = new LinkedHashSet<>();
    private final Map<Long, String> cellBiome = new HashMap<>();
    private final Map<String, Integer> creatures = new TreeMap<>();
    private final Map<String, Sighting> creatureSamples = new TreeMap<>();
    private final Map<String, BlockPos> biomeSamples = new TreeMap<>();
    private long nowMs;
    // Only the last loaded view. Frontier coverage persists for travel, not as
    // proof that every height in a chunk has already been searched.
    private Map<Long, ColumnView[]> previousView = Map.of();
    private final Set<UUID> counted = new HashSet<>();

    private Vec3 origin;
    private String dimension;
    private Vec3 last;
    private double walked;
    private double net;
    private Long target;
    private int targetTick;
    private Vec3 checkPos;
    private int checkTick;
    private int failures;
    private double heading = Double.NaN;
    private Match match;

    FrontierSearch(JsonObject params) {
        for (String name : names(params, "block_targets")) {
            if (name.startsWith("#")) blockTags.add(TagKey.create(Registries.BLOCK, Identifier.parse(name.substring(1))));
            else blockNames.add(strip(name));
        }
        excludedIds = Set.copyOf(names(params, "exclude_entity_ids"));
        for (String name : names(params, "entity_targets")) {
            if (name.startsWith("#")) entityTags.add(TagKey.create(Registries.ENTITY_TYPE, Identifier.parse(name.substring(1))));
            else entityNames.add(strip(name));
        }
        sight = Math.max(16.0, Math.min(64.0, number(params, "sight", 48.0)));
        String direction = text(params, "direction");
        int sector = -1;
        for (int i = 0; i < SECTORS.length; i++) if (SECTORS[i].equals(direction)) sector = i;
        if (!direction.isEmpty() && sector < 0) throw new IllegalArgumentException("unknown_direction");
        hintSector = sector;
        space = text(params, "space").isEmpty() ? "any" : text(params, "space");
        if (!Set.of("any", "surface", "cave").contains(space)) throw new IllegalArgumentException("unknown_space");
        biomes = names(params, "biome").stream().map(FrontierSearch::strip)
            .filter(name -> !name.isEmpty()).distinct().toList();
        dark = params.has("dark") && params.get("dark").getAsBoolean();
        maxDistance = Math.max(32.0, Math.min(4096.0, number(params, "max_distance", 512.0)));
        if (params.has("heading_deg") && params.get("heading_deg").isJsonPrimitive())
            heading = Math.toRadians(params.get("heading_deg").getAsDouble());
        if (params.get("seen") instanceof JsonArray seen) {
            for (JsonElement cell : seen) {
                JsonArray xz = cell.getAsJsonArray();
                known.add(key(xz.get(0).getAsInt(), xz.get(1).getAsInt()));
            }
        }
    }

    /** One tick of the search; null while it goes on. */
    Outcome tick(ClientLevel level, LocalPlayer player, IBaritone baritone, int ticks, long elapsedMs, long timeoutMs) {
        Vec3 at = player.position();
        String here = level.dimension().identifier().toString();
        if (origin == null) {
            origin = at;
            dimension = here;
            last = at;
            checkPos = at;
            checkTick = ticks;
            if (Double.isNaN(heading) && hintSector < 0) {
                // No direction and no earlier search: the way the Body faces.
                double yaw = Math.toRadians(player.getYRot());
                heading = Math.atan2(Math.cos(yaw), -Math.sin(yaw));
            }
        }
        nowMs = elapsedMs;
        if (!here.equals(dimension)) return new Outcome("failed", "dimension_changed");
        walked += Math.hypot(at.x - last.x, at.z - last.z);
        net = Math.hypot(at.x - origin.x, at.z - origin.z);
        last = at;
        if (target == null || ticks % LOOK_TICKS == 0) {
            match = look(level, player);
            if (match != null) return new Outcome("completed", "found");
        }
        // Leave time for the terminal to reach the caller before the run's own deadline.
        if (elapsedMs >= timeoutMs - 1500 || net >= maxDistance) return new Outcome("failed", "budget_spent");
        boolean pick = target == null || reached(at.x, at.z, target, sight);
        if (!pick && ticks - targetTick > 20 && !baritone.getCustomGoalProcess().isActive()
            && !baritone.getPathingBehavior().isPathing()) {
            giveUp();
            pick = true;
        }
        if (!pick && ticks - checkTick >= STALL_TICKS) {
            if (Math.hypot(at.x - checkPos.x, at.z - checkPos.z) < 2.0) {
                giveUp();
                pick = true;
            }
            checkPos = at;
            checkTick = ticks;
        }
        if (failures >= MAX_FAILURES) return new Outcome("failed", "no_route");
        if (!pick) return null;
        Long next = next(level, player);
        if (next == null) return new Outcome("failed", "nothing_unseen_in_reach");
        target = next;
        targetTick = ticks;
        checkPos = at;
        checkTick = ticks;
        double cx = cellX(next) * CELL + 8.0, cz = cellZ(next) * CELL + 8.0;
        heading = Math.atan2(cz - at.z, cx - at.x);
        baritone.getCustomGoalProcess().setGoalAndPath(goal(next, player));
        return null;
    }

    private void giveUp() {
        blocked.add(target);
        failures++;
        target = null;
    }

    private Goal goal(long cell, LocalPlayer player) {
        int x = cellX(cell) * CELL + 8, z = cellZ(cell) * CELL + 8;
        if (space.equals("cave")) return new GoalNear(new BlockPos(x, player.blockPosition().getY(), z), 6);
        return new MineBotClientBody.GoalXZNear(x, z, 6);
    }

    /** Marks the cells now in sight as seen and returns the nearest target in sight, if any. */
    private Match look(ClientLevel level, LocalPlayer player) {
        Vec3 at = player.position();
        int pcx = Math.floorDiv((int) Math.floor(at.x), CELL), pcz = Math.floorDiv((int) Math.floor(at.z), CELL);
        int r = (int) Math.ceil(sight / CELL) + 1;
        Match best = null;
        boolean seekBlocks = !blockNames.isEmpty() || !blockTags.isEmpty();
        Map<Long, ColumnView[]> view = new HashMap<>();
        for (int dx = -r; dx <= r; dx++) {
            for (int dz = -r; dz <= r; dz++) {
                int cx = pcx + dx, cz = pcz + dz;
                double distance = Math.hypot(cx * CELL + 8.0 - at.x, cz * CELL + 8.0 - at.z);
                if (distance > sight + CELL || !Hazards.loaded(level, cx, cz)) continue;
                long cell = key(cx, cz);
                if (distance <= sight && fresh.add(cell)) {
                    failures = 0;
                    BlockPos centre = surface(level, cx * CELL + 8, cz * CELL + 8);
                    String name = level.getBiome(centre).unwrapKey().map(k -> k.identifier().getPath()).orElse("unknown");
                    cellBiome.put(cell, name);
                    if (!name.equals("unknown")) biomeSamples.put(name, centre);
                }
                if (seekBlocks) {
                    ColumnView[] columns = new ColumnView[CELL * CELL];
                    view.put(cell, columns);
                    best = nearer(best, blocksIn(level, player, cx, cz, columns, previousView.get(cell)));
                }
            }
        }
        previousView = view;
        Map<String, Match> nearest = new HashMap<>();
        for (Entity entity : level.entitiesForRendering()) {
            if (entity == player || !(entity instanceof LivingEntity) || !entity.isAlive()) continue;
            double distance = entity.distanceTo(player);
            if (distance > sight) continue;
            String name = BuiltInRegistries.ENTITY_TYPE.getKey(entity.getType()).getPath();
            if (counted.add(entity.getUUID())) creatures.merge(name, 1, Integer::sum);
            boolean wanted = entityNames.contains(name) || entityTags.stream().anyMatch(tag -> entity.getType().builtInRegistryHolder().is(tag));
            Match seen = new Match("entity", name, entity.blockPosition(), distance, entity.getUUID());
            nearest.merge(name, seen, FrontierSearch::nearer);
            if (wanted && !excludedIds.contains(entity.getStringUUID())) best = nearer(best, seen);
        }
        nearest.forEach((kind, seen) -> creatureSamples.put(kind, new Sighting(seen.pos(), nowMs)));
        return best;
    }

    record ColumnView(int low, int high) {
        boolean contains(int y) { return low <= y && y <= high; }
    }

    // Distance uses the same block coordinates as Match.distance. Preserve the
    // existing vertical sampling limits even when the sphere extends farther.
    static ColumnView columnView(int dx, int dz, int feet, int top, boolean ceiling, double sight) {
        double remaining = sight * sight - dx * dx - dz * dz;
        if (remaining < 0) return null;
        int reach = (int) Math.sqrt(remaining);
        int low = ceiling ? feet - BLOCK_SPAN * 2 : Math.min(feet, top) - BLOCK_SPAN;
        int high = ceiling ? feet + BLOCK_SPAN * 2 : Math.max(feet, top) + BLOCK_SPAN;
        return new ColumnView(Math.max(low, feet - reach), Math.min(high, feet + reach));
    }

    private Match blocksIn(ClientLevel level, LocalPlayer player, int cx, int cz, ColumnView[] columns, ColumnView[] old) {
        BlockPos feet = player.blockPosition();
        boolean hasCeiling = level.dimensionType().hasCeiling();
        Match best = null;
        BlockPos.MutableBlockPos pos = new BlockPos.MutableBlockPos();
        for (int x = cx * CELL; x < cx * CELL + CELL; x++) {
            for (int z = cz * CELL; z < cz * CELL + CELL; z++) {
                int index = (x - cx * CELL) * CELL + (z - cz * CELL);
                int top = hasCeiling ? feet.getY() : level.getHeight(Heightmap.Types.WORLD_SURFACE, x, z);
                ColumnView column = columnView(x - feet.getX(), z - feet.getZ(), feet.getY(), top, hasCeiling, sight);
                if (column == null) continue;
                columns[index] = column;
                ColumnView prior = old == null ? null : old[index];
                if (prior != null && prior.contains(column.low()) && prior.contains(column.high())) continue;
                int low = Math.max(level.getMinY(), column.low());
                int high = Math.min(level.getMaxY(), column.high());
                for (int y = low; y <= high; y++) {
                    if (prior != null && prior.contains(y)) continue;
                    BlockState state = level.getBlockState(pos.set(x, y, z));
                    if (state.isAir()) continue;
                    String name = BuiltInRegistries.BLOCK.getKey(state.getBlock()).getPath();
                    if (blockNames.contains(name) || blockTags.stream().anyMatch(state::is)) {
                        BlockPos found = pos.immutable();
                        best = nearer(best, new Match("block", name, found, Math.sqrt(player.blockPosition().distSqr(found)), null));
                    }
                }
            }
        }
        return best;
    }

    /** The unseen cell to walk toward next, or null when no unseen cell lies in reach. */
    private Long next(ClientLevel level, LocalPlayer player) {
        Long best = pickWithin(level, player, sight + 80.0);
        return best != null ? best : pickWithin(level, player, Math.min(maxDistance + sight, 1024.0));
    }

    private Long pickWithin(ClientLevel level, LocalPlayer player, double reach) {
        Vec3 at = player.position();
        // Ground up to a sight past max_distance: the search ends where its walk reaches max_distance, and what
        // lies past that edge is what it walks out to see (a max_distance within sight has nothing else to walk to).
        return nearestFrontier(at.x, at.z, origin.x, origin.z, reach, maxDistance + sight,
            cell -> !fresh.contains(cell) && !known.contains(cell) && !blocked.contains(cell),
            (cx, cz, distance, angle) -> score(level, at.x, at.z, cx, cz, distance, angle));
    }

    interface CellScore {
        double of(int cx, int cz, double distance, double angle);
    }

    /** The open cell within reach of (x, z), and within maxDistance of the origin, with the lowest score less what
     *  it gains away from the origin. */
    static Long nearestFrontier(double x, double z, double originX, double originZ, double reach, double maxDistance,
                                LongPredicate open, CellScore score) {
        int pcx = Math.floorDiv((int) Math.floor(x), CELL), pcz = Math.floorDiv((int) Math.floor(z), CELL);
        int r = (int) Math.ceil(reach / CELL);
        Long best = null;
        double bestScore = Double.MAX_VALUE;
        for (int dx = -r; dx <= r; dx++) {
            for (int dz = -r; dz <= r; dz++) {
                long cell = key(pcx + dx, pcz + dz);
                if (!open.test(cell)) continue;
                double cx = (pcx + dx) * CELL + 8.0, cz = (pcz + dz) * CELL + 8.0;
                double distance = Math.hypot(cx - x, cz - z);
                if (distance > reach || Math.hypot(cx - originX, cz - originZ) > maxDistance) continue;
                double gain = Math.hypot(cx - originX, cz - originZ) - Math.hypot(x - originX, z - originZ);
                double value = score.of(pcx + dx, pcz + dz, distance, Math.atan2(cz - z, cx - x)) - gain;
                if (value < bestScore) {
                    bestScore = value;
                    best = cell;
                }
            }
        }
        return best;
    }

    /** The frontier chosen is near enough to choose the next: its centre within a third of sight. */
    static boolean reached(double x, double z, long cell, double sight) {
        return Math.hypot(cellX(cell) * CELL + 8.0 - x, cellZ(cell) * CELL + 8.0 - z) <= sight / 3.0;
    }

    /**
     * Distance plus the cost of a turn: away from the Agent's direction, else
     * from the heading, a half turn costs as much as walking one sight farther,
     * so a frontier behind the Body is chosen only when none lies near ahead.
     */
    static double walkScore(double distance, double angle, double heading, int hintSector, double sight) {
        if (hintSector >= 0) return distance + 64.0 * turn(angle, hintSector * Math.PI / 4.0) / Math.PI;
        if (!Double.isNaN(heading)) return distance + sight * turn(angle, heading) / Math.PI;
        return distance;
    }

    /** This search's walking score of a cell at that distance and bearing from the Body. */
    double walkScore(double distance, double angle) {
        return walkScore(distance, angle, heading, hintSector, sight);
    }

    /** Repulsion cost around and behind cells whose route already failed, so a wall or lava sea is flanked rather than retried down the same blocked ray. */
    static double blockedPenalty(double x, double z, int cx, int cz, double distance, double angle, Set<Long> blockedCells) {
        if (blockedCells.isEmpty()) return 0.0;
        double penalty = 0.0;
        for (long cell : blockedCells) {
            int bx = cellX(cell), bz = cellZ(cell);
            int cheb = Math.max(Math.abs(cx - bx), Math.abs(cz - bz));
            if (cheb <= 1) return 48.0;
            double bCenterX = bx * CELL + 8.0, bCenterZ = bz * CELL + 8.0;
            double bDist = Math.hypot(bCenterX - x, bCenterZ - z);
            if (bDist >= 1.0 && distance >= bDist - CELL) {
                double bAngle = Math.atan2(bCenterZ - z, bCenterX - x);
                if (turn(angle, bAngle) <= Math.PI / 8.0) return 48.0;
            }
            if (cheb == 2) penalty = Math.max(penalty, 24.0);
        }
        return penalty;
    }

    boolean prefersBiome(String name) {
        for (String part : biomes) if (name.contains(part)) return true;
        return false;
    }

    private double score(ClientLevel level, double x, double z, int cx, int cz, double distance, double angle) {
        double score = walkScore(distance, angle) + blockedPenalty(x, z, cx, cz, distance, angle, blocked);
        if ((biomes.isEmpty() && !dark) || !Hazards.loaded(level, cx, cz)) return score;
        BlockPos ground = surface(level, cx * CELL + 8, cz * CELL + 8);
        if (!biomes.isEmpty()) {
            boolean fits = level.getBiome(ground).unwrapKey().map(k -> prefersBiome(k.identifier().getPath())).orElse(false);
            score += fits ? -48.0 : 24.0;
        }
        if (dark) score += level.getMaxLocalRawBrightness(ground) <= 7 ? -32.0 : 16.0;
        return score;
    }

    private BlockPos surface(ClientLevel level, int x, int z) {
        if ((space.equals("cave") || level.dimensionType().hasCeiling()) && last != null) {
            return BlockPos.containing(x, last.y, z);
        }
        if (level.dimensionType().hasCeiling()) return new BlockPos(x, 64, z);
        return new BlockPos(x, level.getHeight(Heightmap.Types.MOTION_BLOCKING_NO_LEAVES, x, z), z);
    }

    /** Coverage, by compass direction from where the search began, and what was seen on the way. */
    JsonObject facts() {
        JsonObject out = new JsonObject();
        if (origin == null) return out;
        out.add("origin", coordinates(BlockPos.containing(origin)));
        out.addProperty("dimension", dimension);
        out.addProperty("sight", sight);
        out.addProperty("walked", Math.round(walked));
        out.addProperty("net", Math.round(net));
        if (net >= 1.0 && last != null)
            out.addProperty("heading_deg", Math.round(Math.toDegrees(Math.atan2(last.z - origin.z, last.x - origin.x))));
        out.addProperty("cells_seen", fresh.size());
        int fresher = 0;
        for (long cell : fresh) if (!known.contains(cell)) fresher++;
        out.addProperty("cells_new", fresher);
        out.addProperty("cell_size", CELL);
        JsonObject sectors = new JsonObject();
        for (String name : SECTORS) {
            JsonObject sector = new JsonObject();
            sector.addProperty("seen_now", 0);
            sector.addProperty("new", 0);
            sector.addProperty("seen_before", 0);
            sector.addProperty("farthest", 0);
            sector.addProperty("blocked", 0);
            sector.add("biomes", new JsonObject());
            sectors.add(name, sector);
        }
        for (long cell : fresh) {
            JsonObject sector = sectors.getAsJsonObject(sectorOf(cell));
            bump(sector, "seen_now");
            if (!known.contains(cell)) bump(sector, "new");
            double distance = distanceFromOrigin(cell);
            if (distance > sector.get("farthest").getAsDouble()) sector.addProperty("farthest", Math.round(distance));
            String name = cellBiome.getOrDefault(cell, "unknown");
            bump(sector.getAsJsonObject("biomes"), name);
        }
        for (long cell : known) {
            if (distanceFromOrigin(cell) <= maxDistance) bump(sectors.getAsJsonObject(sectorOf(cell)), "seen_before");
        }
        for (long cell : blocked) bump(sectors.getAsJsonObject(sectorOf(cell)), "blocked");
        out.add("by_direction", sectors);
        JsonObject seenCreatures = new JsonObject();
        creatures.forEach(seenCreatures::addProperty);
        out.add("creatures_seen", seenCreatures);
        JsonObject samples = new JsonObject();
        creatureSamples.forEach((name, sample) -> {
            JsonObject entry = new JsonObject();
            entry.add("pos", coordinates(sample.pos()));
            entry.addProperty("age_s", Math.max(0, nowMs - sample.whenMs()) / 1000.0);
            samples.add(name, entry);
        });
        out.add("creature_samples", samples);
        JsonObject places = new JsonObject();
        biomeSamples.forEach((name, pos) -> places.add(name, coordinates(pos)));
        out.add("biome_samples", places);
        out.add("seen_cells", cells(fresh));
        out.add("blocked_cells", cells(blocked));
        if (match != null) out.add("match", match.json());
        return out;
    }

    private String sectorOf(long cell) {
        double angle = Math.atan2(cellZ(cell) * CELL + 8.0 - origin.z, cellX(cell) * CELL + 8.0 - origin.x);
        return SECTORS[Math.floorMod((int) Math.round(angle / (Math.PI / 4.0)), 8)];
    }

    private double distanceFromOrigin(long cell) {
        return Math.hypot(cellX(cell) * CELL + 8.0 - origin.x, cellZ(cell) * CELL + 8.0 - origin.z);
    }

    private static JsonArray cells(Set<Long> cells) {
        JsonArray out = new JsonArray();
        for (long cell : cells) {
            JsonArray xz = new JsonArray();
            xz.add(cellX(cell)); xz.add(cellZ(cell));
            out.add(xz);
        }
        return out;
    }

    private static void bump(JsonObject object, String key) {
        object.addProperty(key, (object.has(key) ? object.get(key).getAsInt() : 0) + 1);
    }

    private static Match nearer(Match a, Match b) {
        if (a == null) return b;
        if (b == null) return a;
        return b.distance() < a.distance() ? b : a;
    }

    private static double turn(double a, double b) {
        double d = Math.abs(a - b) % (2 * Math.PI);
        return d > Math.PI ? 2 * Math.PI - d : d;
    }

    static long key(int cx, int cz) {
        return ((long) cx << 32) | (cz & 0xffffffffL);
    }

    static int cellX(long key) {
        return (int) (key >> 32);
    }

    static int cellZ(long key) {
        return (int) key;
    }

    private static List<String> names(JsonObject params, String field) {
        List<String> out = new ArrayList<>();
        if (params.get(field) instanceof JsonArray values) {
            for (JsonElement value : values) {
                String name = value.getAsString().trim().toLowerCase(Locale.ROOT);
                if (!name.isEmpty()) out.add(name);
            }
        } else {
            String name = text(params, field);
            if (!name.isEmpty()) out.add(name);
        }
        return out;
    }

    private static String strip(String name) {
        return name.trim().toLowerCase(Locale.ROOT).replace("minecraft:", "");
    }

    private static String text(JsonObject params, String field) {
        return params.has(field) && params.get(field).isJsonPrimitive() ? params.get(field).getAsString().trim().toLowerCase(Locale.ROOT) : "";
    }

    private static double number(JsonObject params, String field, double fallback) {
        return params.has(field) && params.get(field).isJsonPrimitive() ? params.get(field).getAsDouble() : fallback;
    }
}
