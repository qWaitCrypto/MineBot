package dev.minebot.client.body.gametest;

import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.world.entity.EntityType;

import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

/** Measure the production protection owner across two consecutive encounters. */
final class SplitFightGameTest {
    private static long spawned;
    private static TestServerContext world;

    static void run(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("difficulty normal");
        server.runCommand("time set midnight");
        server.runCommand("clear @p");
        server.runCommand("give @p iron_sword");
        server.runCommand("summon husk 5.5 120 4.5 {Health:2f,PersistenceRequired:1b}");
        context.waitFor(c -> !c.level.getEntities(c.player, c.player.getBoundingBox().inflate(6),
            e -> e.isAlive() && e.getType() == EntityType.HUSK).isEmpty(), 150);
        spawned = 0;
        world = server;
        JsonObject result;
        try {
            result = ConfinedWorkClientGameTest.runProcess(context, "session:splitFight", "{}", 1800, null);
        } finally {
            world = null;
        }
        long delay = -1;
        for (var start : result.getAsJsonArray("starts")) {
            if (start.getAsLong() >= spawned) {
                delay = start.getAsLong() - spawned;
                break;
            }
        }
        System.out.println("MINEBOT_VERIFY split delay_ms=" + delay + " spawned=" + spawned + " " + result);
        check(spawned > 0 && result.get("observed").getAsInt() >= 3, "three children not observed");
        check(delay >= 0 && delay <= 1000 && result.get("max_gap_ms").getAsLong() <= 1000
            && result.get("max_sample_ms").getAsLong() < 1000, "split fight timing " + result);
    }

    static void tick(ClientGameTestContext context) {
        if (spawned != 0 || context.computeOnClient(c -> !c.level.getEntities(c.player,
                c.player.getBoundingBox().inflate(32), e -> e.isAlive() && e.getType() == EntityType.HUSK).isEmpty())) return;
        spawned = System.currentTimeMillis();
        for (int z = -1; z <= 1; z++) {
            world.runCommand("execute at @p run summon zombie ~2 ~ ~" + z
                + " {IsBaby:1b,Health:2f,PersistenceRequired:1b}");
        }
    }
}
