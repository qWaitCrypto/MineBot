package dev.minebot.client.body.gametest;

import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientTickEvents;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;

/**
 * Wall time the client thread spends in each of its ticks, and between the
 * ends of consecutive ticks, while recording. The instincts run on this
 * thread: a long tick is a tick in which none of them could act.
 */
final class TickClock {
    // A tick past this is logged by its index, to tell which work it held.
    private static final long LONG_TICK_NS = 30_000_000L;
    private static boolean registered;
    private static boolean on;
    private static long started;
    private static long lastEnd;
    private static long longestTick;
    private static long longestGap;
    private static int ticks;

    record Reading(int ticks, double longestTickMs, double longestGapMs) {}

    private TickClock() {}

    static void start(ClientGameTestContext context) {
        context.runOnClient(client -> {
            if (!registered) {
                registered = true;
                ClientTickEvents.START_CLIENT_TICK.register(c -> {
                    if (on) started = System.nanoTime();
                });
                ClientTickEvents.END_CLIENT_TICK.register(c -> {
                    if (!on || started == 0) return;
                    long now = System.nanoTime();
                    longestTick = Math.max(longestTick, now - started);
                    if (now - started > LONG_TICK_NS) {
                        System.out.println("MINEBOT_TICK long tick " + ticks + " took " + (now - started) / 1e6 + " ms");
                    }
                    if (lastEnd != 0) longestGap = Math.max(longestGap, now - lastEnd);
                    lastEnd = now;
                    ticks++;
                });
            }
            on = true;
            started = 0;
            lastEnd = 0;
            longestTick = 0;
            longestGap = 0;
            ticks = 0;
        });
    }

    static Reading stop(ClientGameTestContext context) {
        return context.computeOnClient(client -> {
            on = false;
            return new Reading(ticks, longestTick / 1e6, longestGap / 1e6);
        });
    }
}
