package dev.minebot.client.body.gametest;

import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.monster.Phantom;
import net.minecraft.world.entity.player.Player;

import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

/**
 * Deep-water flying melee regression GameTest:
 * 1) Low-HP underwater SURFACE instinct must preempt / not be masked by AVERT_BLOW
 *    during engageEntity so air never drops to <= 0.
 * 2) Afloat in deep water with a stone_sword against airborne phantoms, the Body
 *    must stay buoyant near the surface rather than sinking into underwater Baritone
 *    pursuits.
 */
final class FlyingMeleeWaterGameTest {
    private static final int Y = 120;

    private FlyingMeleeWaterGameTest() {}

    static void run(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty normal");
        server.runCommand("time set midnight");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("gamerule minecraft:advance_time false");
        lowHpUnderwaterSurfaceNotMasked(context, server, body);
        deepWaterBuoyancyAgainstAirborneFliers(context, server, body);
        lowAltitudeAirborneTargetSurfaceSwim(context, server, body);
    }

    private static void buildPool(ClientGameTestContext context, TestServerContext server, BodyIpc body, double py, int health, int air) {
        body.primitive("stop", new JsonObject());
        server.runCommand("kill @e[type=!minecraft:player]");
        server.runCommand("clear @p");
        server.runCommand("fill -6 " + (Y - 9) + " -6 6 " + (Y + 12) + " 6 air");
        server.runCommand("fill -5 " + (Y - 8) + " -5 5 " + (Y - 8) + " 5 stone");
        server.runCommand("fill -5 " + (Y - 7) + " -5 5 " + (Y - 1) + " 5 water");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:stone_sword 1");
        server.runCommand("tp @p 0.5 " + py + " 0.5 0 0");
        server.runOnServer(s -> {
            Player player = s.getPlayerList().getPlayers().getFirst();
            player.setHealth(health);
            player.setAirSupply(air);
            player.getFoodData().setFoodLevel(20);
        });
        context.waitFor(c -> Math.abs(c.player.getX() - 0.5) < 0.5 && c.player.isInWater(), 200);
    }

    private static void lowHpUnderwaterSurfaceNotMasked(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        buildPool(context, server, body, Y - 4.0, 2, 90);
        server.runCommand("summon minecraft:phantom 0.5 " + (Y + 2.5) + " 1.5 {Size:0,PersistenceRequired:1b}");
        context.waitFor(c -> !c.level.getEntities(c.player, c.player.getBoundingBox().inflate(16),
            e -> e.getType() == EntityType.PHANTOM).isEmpty(), 200);

        JsonObject engage = new JsonObject();
        engage.addProperty("target_type", "phantom");
        engage.addProperty("style", "fight");
        String id = body.startCommand("engageEntity", engage, 160);

        int[] minAir = {300};
        boolean[] sawSurface = {false};
        int[] startTick = {context.computeOnClient(c -> c.player.tickCount)};
        int[] maxObservedY = {Integer.MIN_VALUE};
        JsonObject terminal = body.terminal(id, 180, () -> {
            int air = context.computeOnClient(c -> c.player.getAirSupply());
            if (air < minAir[0]) minAir[0] = air;
            int y = context.computeOnClient(c -> c.player.getBlockY());
            if (y > maxObservedY[0]) maxObservedY[0] = y;
            JsonObject state = body.state();
            if (state.has("instinct") && state.get("instinct").isJsonObject()) {
                var active = state.getAsJsonObject("instinct").get("active");
                if (active != null && !active.isJsonNull() && "surface".equals(active.getAsString())) {
                    sawSurface[0] = true;
                }
            }
            if (context.computeOnClient(c -> c.player.tickCount) - startTick[0] >= 100 && sawSurface[0] && air > 100) {
                body.cancel(id);
            }
        });
        int finalAir = context.computeOnClient(c -> c.player.getAirSupply());
        boolean alive = context.computeOnClient(c -> c.player.isAlive());
        System.out.println("MINEBOT_FLYING_WATER LOW_HP_SURFACE sawSurface=" + sawSurface[0]
            + " minAir=" + minAir[0] + " finalAir=" + finalAir + " maxY=" + maxObservedY[0]
            + " alive=" + alive + " terminal=" + terminal.get("status") + "/" + terminal.get("reason"));
        check(alive, "Player died underwater while low-HP SURFACE should outrank AVERT_BLOW");
        check(sawSurface[0], "SURFACE instinct never activated under low-HP engageEntity underwater");
        check(minAir[0] > 0, "Air supply dropped to <= 0 (" + minAir[0] + ") during underwater engageEntity");
    }

    private static void deepWaterBuoyancyAgainstAirborneFliers(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        buildPool(context, server, body, Y - 1.2, 20, 300);
        // Spawn one phantom close overhead (within reach / swoop) and one circling higher.
        server.runCommand("summon minecraft:phantom 0.5 " + (Y + 1.2) + " 1.8 {Size:0,PersistenceRequired:1b}");
        server.runCommand("summon minecraft:phantom -1.0 " + (Y + 5.0) + " -1.0 {Size:0,PersistenceRequired:1b}");
        context.waitFor(c -> c.level.getEntities(c.player, c.player.getBoundingBox().inflate(16),
            e -> e.getType() == EntityType.PHANTOM).size() >= 2, 200);

        JsonObject engage = new JsonObject();
        engage.addProperty("target_type", "phantom");
        engage.addProperty("style", "fight");
        String id = body.startCommand("engageEntity", engage, 180);

        double[] minY = {Double.MAX_VALUE};
        int[] minAir = {300};
        JsonObject terminal = body.terminal(id, 220, () -> {
            double y = context.computeOnClient(c -> c.player.getY());
            int air = context.computeOnClient(c -> c.player.getAirSupply());
            if (y < minY[0]) minY[0] = y;
            if (air < minAir[0]) minAir[0] = air;
        });
        float phantomDamageTotal = server.computeOnServer(s -> {
            float lost = 0.0f;
            var phantoms = s.overworld().getEntities(EntityType.PHANTOM, e -> e instanceof Phantom);
            for (var p : phantoms) lost += Math.max(0.0f, p.getMaxHealth() - p.getHealth());
            return lost + (2 - phantoms.size()) * 20.0f;
        });
        JsonObject steps = terminal.has("step_ticks") && terminal.get("step_ticks").isJsonObject()
            ? terminal.getAsJsonObject("step_ticks") : new JsonObject();
        int divingTicks = steps.has("diving") ? steps.get("diving").getAsInt() : 0;
        int waitAirborneWater = steps.has("waiting-airborne-water") ? steps.get("waiting-airborne-water").getAsInt() : 0;
        int attacks = terminal.has("attacks") ? terminal.get("attacks").getAsInt() : 0;
        System.out.println("MINEBOT_FLYING_WATER DEEP_WATER minY=" + minY[0] + " minAir=" + minAir[0]
            + " divingTicks=" + divingTicks + " waitAirborneWater=" + waitAirborneWater
            + " attacks=" + attacks
            + " phantomDamage=" + phantomDamageTotal
            + " steps=" + steps + " terminal=" + terminal.get("status") + "/" + terminal.get("reason"));
        check(minY[0] >= Y - 2.5, "Player sank too deep while fighting airborne phantoms: minY=" + minY[0]);
        check(minAir[0] > 0, "Player air dropped to <= 0 while fighting airborne phantoms: minAir=" + minAir[0]);
        check(divingTicks == 0, "Expected 0 underwater diving ticks against airborne phantoms, got " + divingTicks);
        check(attacks > 0, "Expected at least 1 attack landed against swooping phantoms, got " + attacks);
        check(phantomDamageTotal > 0.0f, "Expected real damage dealt to phantoms, got " + phantomDamageTotal);
    }

    private static void lowAltitudeAirborneTargetSurfaceSwim(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        buildPool(context, server, body, Y - 1.2, 20, 300);
        // Hover a melee flier just above the water surface horizontally outside reach (~4.0 blocks away).
        server.runCommand("summon minecraft:phantom 0.5 " + (Y + 0.3) + " 4.5 {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
        context.waitFor(c -> !c.level.getEntities(c.player, c.player.getBoundingBox().inflate(16),
            e -> e.getType() == EntityType.PHANTOM).isEmpty(), 200);

        JsonObject engage = new JsonObject();
        engage.addProperty("target_type", "phantom");
        engage.addProperty("style", "fight");
        String id = body.startCommand("engageEntity", engage, 180);

        double[] minY = {Double.MAX_VALUE};
        int[] minAir = {300};
        JsonObject terminal = body.terminal(id, 220, () -> {
            double y = context.computeOnClient(c -> c.player.getY());
            int air = context.computeOnClient(c -> c.player.getAirSupply());
            if (y < minY[0]) minY[0] = y;
            if (air < minAir[0]) minAir[0] = air;
        });
        float phantomDamageTotal = server.computeOnServer(s -> {
            var phantoms = s.overworld().getEntities(EntityType.PHANTOM, e -> e instanceof Phantom);
            if (phantoms.isEmpty()) return 20.0f;
            var p = phantoms.getFirst();
            return Math.max(0.0f, p.getMaxHealth() - p.getHealth());
        });
        JsonObject steps = terminal.has("step_ticks") && terminal.get("step_ticks").isJsonObject()
            ? terminal.getAsJsonObject("step_ticks") : new JsonObject();
        int divingTicks = steps.has("diving") ? steps.get("diving").getAsInt() : 0;
        int surfaceSwimTicks = steps.has("swimming-surface-airborne") ? steps.get("swimming-surface-airborne").getAsInt() : 0;
        int attacks = terminal.has("attacks") ? terminal.get("attacks").getAsInt() : 0;
        System.out.println("MINEBOT_FLYING_WATER LOW_ALT_SURFACE_SWIM minY=" + minY[0] + " minAir=" + minAir[0]
            + " divingTicks=" + divingTicks + " surfaceSwimTicks=" + surfaceSwimTicks
            + " attacks=" + attacks + " phantomDamage=" + phantomDamageTotal
            + " steps=" + steps + " terminal=" + terminal.get("status") + "/" + terminal.get("reason"));
        check(surfaceSwimTicks > 0, "Expected proactive swimming-surface-airborne ticks, got 0 (steps=" + steps + ")");
        check(divingTicks == 0, "Expected 0 underwater diving ticks against low-altitude airborne phantom, got " + divingTicks);
        check(minY[0] >= Y - 2.5, "Player sank too deep while approaching low-altitude phantom: minY=" + minY[0]);
        check(minAir[0] > 0, "Player air dropped to <= 0 while approaching low-altitude phantom: minAir=" + minAir[0]);
        check(attacks > 0, "Expected at least 1 attack landed after surface swim, got " + attacks);
        check(phantomDamageTotal > 0.0f, "Expected real damage dealt to low-altitude phantom, got " + phantomDamageTotal);
    }
}
