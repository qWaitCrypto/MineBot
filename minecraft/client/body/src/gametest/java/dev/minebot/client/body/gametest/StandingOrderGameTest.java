package dev.minebot.client.body.gametest;

import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;

import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

/** Twelve independent projectile arrivals, read and acted on by the real Python loop. */
final class StandingOrderGameTest {
    static volatile boolean armed;
    private static TestServerContext world;
    private static int ticks;

    static void run(ClientGameTestContext context, TestServerContext server) {
        world = server;
        ticks = 0;
        armed = false;
        try {
            var result = ConfinedWorkClientGameTest.runProcess(context, "session:standingOrder", "{}", 1600, null);
            System.out.println("MINEBOT_VERIFY standingOrder " + result);
            check(result.get("held").getAsInt() == 12 && result.get("starts").getAsInt() == 12,
                "unmatched arrivals " + result);
            check(result.get("median").getAsDouble() <= 100 && result.get("p90").getAsDouble() <= 200,
                "order dispatch latency " + result);
        } finally {
            world = null;
        }
    }

    static void tick() {
        // Space the shots so each shield action ends before the next new predicate.
        if (armed && ticks < 12 * 40 && ticks++ % 40 == 0) {
            world.runCommand("execute at @p run summon arrow ~7 ~1 ~ {Motion:[-0.8d,0.0d,0.0d],NoGravity:1b}");
        }
    }
}
