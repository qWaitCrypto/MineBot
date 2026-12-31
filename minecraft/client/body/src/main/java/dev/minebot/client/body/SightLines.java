package dev.minebot.client.body;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.Pose;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

/**
 * Which creatures would see the Body standing at each of some points: the
 * game's own sight line of a mob, from its eyes to the Body's eyes, stopped
 * by blocks as they collide (glass and leaves stop it, a slab or a fence by
 * its box), not by fluids, and none past 128 blocks. A fact of the world as
 * the client holds it; what is safe is not said here.
 */
final class SightLines {
    // The rays are cast on the client's thread: at most this many points,
    // this many creatures, and only creatures this near the Body. What is
    // left out is said as not checked.
    static final int POINTS_MOST = 32;
    static final int WATCHERS_MOST = 8;
    static final double WATCHER_RADIUS = 24.0;

    private SightLines() {
    }

    /** perceive("sightLines", {points: [[x, y, z], ...] feet positions, entities: [uuid, ...]}). */
    static void read(Minecraft client, JsonObject params, JsonObject data) {
        JsonArray rawPoints = params.has("points") && params.get("points").isJsonArray() ? params.getAsJsonArray("points") : new JsonArray();
        JsonArray rawIds = params.has("entities") && params.get("entities").isJsonArray() ? params.getAsJsonArray("entities") : new JsonArray();
        java.util.Map<String, Entity> byId = new java.util.HashMap<>();
        for (Entity entity : client.level.entitiesForRendering()) byId.put(entity.getUUID().toString(), entity);
        java.util.List<LivingEntity> watchers = new java.util.ArrayList<>();
        JsonArray notChecked = new JsonArray();
        for (var raw : rawIds) {
            String id = raw.getAsString();
            Entity entity = byId.get(id);
            String reason = null;
            if (!(entity instanceof LivingEntity living) || !living.isAlive()) reason = "not_found";
            else if (living.distanceTo(client.player) > WATCHER_RADIUS) reason = "beyond_24_blocks";
            else if (watchers.size() >= WATCHERS_MOST) reason = "over_limit";
            else watchers.add(living);
            if (reason != null) {
                JsonObject skipped = new JsonObject();
                skipped.addProperty("id", id);
                skipped.addProperty("reason", reason);
                notChecked.add(skipped);
            }
        }
        double eye = client.player.getDimensions(Pose.STANDING).eyeHeight();
        JsonArray points = new JsonArray();
        int index = 0;
        for (var raw : rawPoints) {
            JsonArray xyz = raw.getAsJsonArray();
            double x = xyz.get(0).getAsDouble(), y = xyz.get(1).getAsDouble(), z = xyz.get(2).getAsDouble();
            JsonObject point = new JsonObject();
            point.add("pos", xyz);
            points.add(point);
            if (index++ >= POINTS_MOST) {
                point.addProperty("checked", false);
                point.addProperty("reason", "over_limit");
                continue;
            }
            if (!Hazards.loaded(client.level, BlockPos.containing(x, y, z))) {
                point.addProperty("checked", false);
                point.addProperty("observed", false);
                point.addProperty("reason", "chunk_not_loaded");
                continue;
            }
            Vec3 to = new Vec3(x, y + eye, z);
            JsonArray seenBy = new JsonArray();
            JsonArray hiddenFrom = new JsonArray();
            for (LivingEntity watcher : watchers) {
                Vec3 from = new Vec3(watcher.getX(), watcher.getEyeY(), watcher.getZ());
                boolean sees = from.distanceTo(to) <= 128.0 && client.level.clip(new ClipContext(from, to,
                    ClipContext.Block.COLLIDER, ClipContext.Fluid.NONE, watcher)).getType() == HitResult.Type.MISS;
                (sees ? seenBy : hiddenFrom).add(watcher.getUUID().toString());
            }
            point.addProperty("checked", true);
            point.add("seen_by", seenBy);
            point.add("hidden_from", hiddenFrom);
        }
        data.add("points", points);
        data.add("not_checked", notChecked);
    }
}
