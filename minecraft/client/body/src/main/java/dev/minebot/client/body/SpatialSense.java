package dev.minebot.client.body;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.util.List;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.tags.BlockTags;
import net.minecraft.tags.FluidTags;
import net.minecraft.tags.TagKey;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.material.Fluid;

/** Bounded client-thread scan. Distances are column steps, including on diagonals. */
public final class SpatialSense {
    private static final int RAY_RANGE = 8, DROP_RANGE = 32, SLICE_RADIUS = 3;
    // Continue along the original floor for one chunk past the first missing support.
    private static final int SPAN_RANGE = 16;
    private static final int[][] STEPS = {{0,-1},{1,-1},{1,0},{1,1},{0,1},{-1,1},{-1,0},{-1,-1}};
    private static final String[] DIRECTIONS = {"N","NE","E","SE","S","SW","W","NW"};
    private static final String[] LAYERS = {"below", "feet", "head", "above"};
    private record FluidGlyph(TagKey<Fluid> tag, char source, char flow) {
        private static final List<FluidGlyph> PALETTE = List.of(
            new FluidGlyph(FluidTags.WATER, 'W', 'w'), new FluidGlyph(FluidTags.LAVA, 'L', 'l'));
    }

    @FunctionalInterface
    interface Cells {
        char at(int x, int y, int z);
    }

    private SpatialSense() {}

    public static JsonObject scan(Level level, BlockPos feet) {
        return scan(level, feet, null);
    }

    static JsonObject scan(Level level, BlockPos feet, JsonArray facts) {
        BlockPos.MutableBlockPos pos = new BlockPos.MutableBlockPos();
        // The rays precede the slices and can visit the same cell several times.
        var seen = new java.util.HashSet<Long>();
        JsonObject out = scan((x, y, z) -> {
            pos.set(feet.getX() + x, feet.getY() + y, feet.getZ() + z);
            if (!Hazards.loaded(level, pos)) return '?';
            var block = level.getBlockState(pos);
            if (facts != null && Math.abs(x) <= SLICE_RADIUS && Math.abs(z) <= SLICE_RADIUS
                    && y >= -1 && y < LAYERS.length - 1 && seen.add(pos.asLong())) {
                facts.add(MineBotClientBody.blockFact(block, pos));
            }
            return glyph(block);
        });
        // Light in the feet cell of each side (N, E, S, W) as the player sees it now: night darkens the sky part.
        JsonObject light = new JsonObject();
        for (int i = 0; i < STEPS.length; i += 2) {
            BlockPos side = feet.offset(STEPS[i][0], 0, STEPS[i][1]);
            if (Hazards.loaded(level, side)) light.addProperty(DIRECTIONS[i], level.getMaxLocalRawBrightness(side));
        }
        out.add("side_light", light);
        // What an 'X' cell next to the Body is, by name, and whether it has no collision box (a fern, tall
        // grass, one layer of snow, a flower): the Body walks through those as through air.
        JsonObject others = new JsonObject();
        for (int y = -1; y < LAYERS.length - 1; y++) {
            for (int dx = -1; dx <= 1; dx++) {
                for (int dz = -1; dz <= 1; dz++) {
                    pos.set(feet.getX() + dx, feet.getY() + y, feet.getZ() + dz);
                    if (!Hazards.loaded(level, pos)) continue;
                    var block = level.getBlockState(pos);
                    if (glyph(block) != 'X') continue;
                    JsonObject other = new JsonObject();
                    other.addProperty("block", BuiltInRegistries.BLOCK.getKey(block.getBlock()).getPath());
                    other.addProperty("passable", block.getFluidState().isEmpty() && block.getCollisionShape(level, pos).isEmpty());
                    others.add(dx + "," + y + "," + dz, other);
                }
            }
        }
        out.add("others", others);
        return out;
    }

    private static char glyph(net.minecraft.world.level.block.state.BlockState block) {
        if (block.isAir()) return 'A';
        var fluid = block.getFluidState();
        if (!fluid.isEmpty()) {
            for (var glyph : FluidGlyph.PALETTE) {
                if (fluid.is(glyph.tag())) return fluid.isSource() ? glyph.source() : glyph.flow();
            }
            return 'X';
        }
        if (block.is(BlockTags.LOGS)) return 'T';
        return block.isSolid() ? 'S' : 'X';
    }

    static JsonObject scan(Cells cells) {
        long started = System.nanoTime();
        JsonObject out = new JsonObject();
        JsonArray rays = new JsonArray();
        for (int i = 0; i < STEPS.length; i++) {
            rays.add(ray(cells, DIRECTIONS[i], STEPS[i][0], STEPS[i][1]));
        }
        out.add("rays", rays);
        JsonObject slices = new JsonObject();
        for (int layer = 0; layer < LAYERS.length; layer++) {
            JsonArray rows = new JsonArray();
            for (int z = -SLICE_RADIUS; z <= SLICE_RADIUS; z++) {
                StringBuilder row = new StringBuilder(2 * SLICE_RADIUS + 1);
                for (int x = -SLICE_RADIUS; x <= SLICE_RADIUS; x++) {
                    row.append(cells.at(x, layer - 1, z));
                }
                rows.add(row.toString());
            }
            slices.add(LAYERS[layer], rows);
        }
        out.add("slices", slices);
        out.addProperty("elapsed_us", (System.nanoTime() - started) / 1000L);
        return out;
    }

    private static JsonObject ray(Cells cells, String direction, int dx, int dz) {
        int walked = 0, height = 0;
        String drop = "-", blocker = "--";
        JsonObject span = null;
        for (int distance = 1; distance <= RAY_RANGE; distance++) {
            int x = dx * distance, z = dz * distance;
            char feet = cells.at(x, height, z), head = cells.at(x, height + 1, z);
            if (solid(feet) && head == 'A') {
                // A one-block rise with clearance throughout the move.
                char above = cells.at(x, height + 2, z);
                char lift = cells.at(x - dx, height + 2, z - dz);
                if (above == 'A' && lift == 'A') {
                    height++;
                    walked = distance;
                    continue;
                }
                blocker = distance + ":" + (above != 'A' ? above : lift);
                break;
            }
            if (feet != 'A' || head != 'A') {
                blocker = distance + ":" + (feet != 'A' ? feet : head);
                break;
            }
            char support = cells.at(x, height - 1, z);
            if (!solid(support)) {
                span = floorSpan(cells, distance, height - 1, dx, dz);
                drop = distance + ":" + depth(cells, x, height - 1, z, support, span);
                break;
            }
            walked = distance;
        }
        JsonObject ray = new JsonObject();
        ray.addProperty("direction", direction);
        ray.addProperty("walkable", walked);
        ray.addProperty("height_change", height);
        ray.addProperty("drop", drop);
        if (span != null) ray.add("floor_span", span);
        ray.addProperty("blocker", blocker);
        return ray;
    }

    /** A log is solid footing; it has its own glyph because trees are a resource. */
    private static boolean solid(char cell) {
        return cell == 'S' || cell == 'T';
    }

    /** Measure consecutive missing floor cells. X, unloaded cells and the range end never prove a far bank. */
    private static JsonObject floorSpan(Cells cells, int first, int floor, int dx, int dz) {
        var span = new JsonObject();
        span.addProperty("first_step", first);
        span.addProperty("floor_dy", floor);
        int width = 0;
        for (; width <= SPAN_RANGE; width++) {
            int step = first + width;
            char block = cells.at(dx * step, floor, dz * step);
            if (solid(block)) {
                span.addProperty("width", width);
                span.addProperty("support_step", step);
                span.addProperty("feet", String.valueOf(cells.at(dx * step, floor + 1, dz * step)));
                span.addProperty("head", String.valueOf(cells.at(dx * step, floor + 2, dz * step)));
                return span;
            }
            if ("AWwLl".indexOf(block) < 0 || width == SPAN_RANGE) break;
        }
        span.addProperty("observed_width", width);
        return span;
    }

    private static String depth(Cells cells, int x, int floor, int z, char support, JsonObject span) {
        if (support == '?') return "?";
        for (int depth = 0; depth <= DROP_RANGE; depth++) {
            char cell = depth == 0 ? support : cells.at(x, floor - depth, z);
            if (!span.has("fluid") && "WwLl".indexOf(cell) >= 0) {
                span.addProperty("fluid", "Ww".indexOf(cell) >= 0 ? "water" : "lava");
                span.addProperty("fluid_below_floor", depth);
            }
            if (cell == '?') return "?";
            if (solid(cell)) return Integer.toString(depth);
        }
        return ">" + DROP_RANGE;
    }
}
