package dev.minebot.client.body.gametest;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.stats.Stats;
import net.minecraft.world.entity.EntityType;

import java.util.ArrayList;
import java.util.List;

import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

/**
 * Keeping away on open ground: an empty-handed Body at night with a zombie
 * coming at it from eight blocks, driven for 15 s the way the reflex drives a
 * move_away (each act walks to the escape the Body's state plans, with the
 * until and the time the move_away gives it; between acts the reflex takes
 * about a second to build a frame and ask Decision). The Body must take
 * no hit, the zombie must end farther off than it began, and while the
 * zombie can still reach it (the state's exposure_here takes health within
 * 10 s) the Body must cover the ground at about a player's run: a sprint is
 * 5.6 blocks a second, a walk 4.3, a zombie slower than a walk. Once nothing
 * can reach it the Body may stand.
 *
 * Cases: fleeOpen (flat stone), fleeSteps (the same with a one-block step up
 * and a step down every four blocks across the way out).
 */
final class FleeGameTests {
    private FleeGameTests() {}

    /** How long the Body is driven. */
    private static final int DRIVE_TICKS = 300;
    /** What the reflex gives a move_away to an escape the state planned: three checks, away when nothing can take health within 10 s. */
    private static final int LEGS = 3;
    private static final double WITHIN_S = 10.0;
    private static final double MAX_DAMAGE = 0.0;
    /** The reflex's stop-ask-restart between two acts: the frame is built and Decision answers. */
    private static final int BETWEEN_ACTS_TICKS = 20;
    /** The pace the Body must hold while it can be reached, gaps between acts included: about a walk's 4.3 blocks a second or more. */
    private static final double LEAST_MEAN_SPEED = 4.0;

    private static final double START_X = -59.5, START_Z = 0.5, Y = 120;

    static void run(ClientGameTestContext context, TestServerContext server, BodyIpc body, String name) {
        boolean steps = name.equals("fleeSteps");
        if (!steps && !name.equals("fleeOpen")) throw new AssertionError("no flee case " + name);
        ground(context, server, steps);
        server.runCommand("summon zombie " + (START_X - 8) + " " + Y + " " + START_Z
            + " {PersistenceRequired:1b,IsBaby:0b,CanPickUpLoot:0b}");
        context.waitFor(c -> !c.level.getEntities(c.player, c.player.getBoundingBox().inflate(16),
            e -> e.getType() == EntityType.ZOMBIE).isEmpty(), 100);
        // The zombie has seen the Body and turned on it before the drive starts.
        context.waitTicks(10);
        Drive drive = drive(context, server, body);
        System.out.println("MINEBOT_FLEE case=" + name + " seconds=" + round(drive.seconds())
            + " mean_speed=" + round(drive.path() / drive.seconds()) + " net_speed=" + round(drive.net() / drive.seconds())
            + " path=" + round(drive.path()) + " net=" + round(drive.net())
            + " zombie_start=" + round(drive.startGap()) + " zombie_least=" + round(drive.leastGap())
            + " zombie_end=" + round(drive.endGap()) + " health_lost=" + round(drive.healthLost()) + " deaths=" + drive.deaths()
            + " flee_speed=" + round(drive.fleeSpeed()) + " away_at_s=" + drive.awayAt()
            + " acting_speed=" + round(drive.actingPath() / Math.max(0.05, drive.actingSeconds()))
            + " acts=" + drive.acts().size() + " gap_by_second=" + drive.gapBySecond() + " acts_seen=" + drive.acts());
        check(drive.deaths() == 0 && drive.healthLost() == 0, name + ": the zombie hit the Body (lost " + drive.healthLost() + ")");
        check(drive.endGap() > drive.startGap(), name + ": the zombie ended no farther off (" + drive.startGap() + " -> " + drive.endGap() + ")");
        check(drive.fleeSpeed() >= LEAST_MEAN_SPEED, name + ": while reachable the Body ran at " + round(drive.fleeSpeed())
            + " blocks a second, short of " + LEAST_MEAN_SPEED);
        System.out.println("MINEBOT_FLEE PASS " + name);
    }

    /** Flat stone 141 x 121 with its top at Y and nothing above; with steps, a one-block step up and down every four blocks across x. */
    private static void ground(ClientGameTestContext context, TestServerContext server, boolean steps) {
        server.runCommand("difficulty normal");
        server.runCommand("time set midnight");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("forceload add -80 -60 60 60");
        server.runCommand("kill @e[type=!minecraft:player]");
        for (int y = (int) Y - 1; y <= Y + 6; y++) {
            server.runCommand("fill -80 " + y + " -60 60 " + y + " 60 " + (y == Y - 1 ? "stone" : "air"));
        }
        if (steps) {
            for (int x = (int) START_X + 4; x <= 56; x += 8) server.runCommand("fill " + x + " " + (int) Y + " -60 " + (x + 3) + " " + (int) Y + " 60 stone");
        }
        server.runCommand("clear @p");
        server.runCommand("effect clear @p");
        server.runCommand("attribute @p minecraft:max_health base set 20");
        server.runCommand("effect give @p minecraft:instant_health 1 5 true");
        server.runCommand("effect give @p minecraft:saturation 1 20 true");
        server.runCommand("tp @p " + START_X + " " + Y + " " + START_Z + " -90 0");
        context.waitFor(c -> c.player.onGround() && Math.abs(c.player.getX() - START_X) < 0.01 && c.player.getHealth() >= 20, 200);
        context.waitTicks(10);
    }

    private record Drive(double seconds, double path, double net, double startGap, double leastGap, double endGap,
                         double healthLost, int deaths, List<String> acts, List<Double> gapBySecond, double actingPath,
                         double actingSeconds, double fleeSpeed, double awayAt) {}

    /** Samples kept each tick of the drive: where the Body is, the zombie's distance and the Body's health. */
    private static final class Samples {
        final int start;
        double path, lastX, lastZ, startX, startZ, startGap = Double.NaN, leastGap = Double.POSITIVE_INFINITY, endGap = Double.NaN;
        float startHealth = -1, leastHealth = Float.MAX_VALUE;
        int lastTick = -1;
        // Ground covered and ticks spent while an act runs, gaps between acts left out.
        boolean acting;
        double actingPath;
        int actingTicks;
        // The tick the state first said nothing can reach the Body, and the ground covered by then; -1 while reachable.
        int awayTick = -1;
        double awayPath;
        final List<Double> bySecond = new ArrayList<>();

        Samples(int start) { this.start = start; }

        boolean over(ClientGameTestContext context) {
            return context.computeOnClient(c -> c.player.tickCount) - start >= DRIVE_TICKS;
        }

        void take(ClientGameTestContext context) {
            double[] now = context.computeOnClient(c -> {
                double gap = Double.POSITIVE_INFINITY;
                for (var e : c.level.getEntities(c.player, c.player.getBoundingBox().inflate(64), e -> e.getType() == EntityType.ZOMBIE)) {
                    gap = Math.min(gap, Math.hypot(e.getX() - c.player.getX(), e.getZ() - c.player.getZ()));
                }
                return new double[] {c.player.tickCount, c.player.getX(), c.player.getZ(), gap,
                    c.player.isDeadOrDying() ? 0.0 : c.player.getHealth()};
            });
            int tick = (int) now[0] - start;
            if (tick > DRIVE_TICKS || tick == lastTick) return;
            if (lastTick < 0) {
                startX = lastX = now[1];
                startZ = lastZ = now[2];
                startGap = now[3];
                startHealth = (float) now[4];
            }
            double step = Math.hypot(now[1] - lastX, now[2] - lastZ);
            path += step;
            if (acting && lastTick >= 0) {
                actingPath += step;
                actingTicks += tick - lastTick;
            }
            lastX = now[1];
            lastZ = now[2];
            leastGap = Math.min(leastGap, now[3]);
            endGap = now[3];
            leastHealth = Math.min(leastHealth, (float) now[4]);
            if (tick % 20 == 0) bySecond.add(round(now[3]));
            lastTick = tick;
        }
    }

    private static Drive drive(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int deathsBefore = deaths(server);
        Samples samples = new Samples(context.computeOnClient(c -> c.player.tickCount));
        samples.take(context);
        List<String> acts = new ArrayList<>();
        while (!samples.over(context)) {
            JsonObject state = body.state();
            if (samples.awayTick < 0 && reachesHealth(state) <= MAX_DAMAGE) {
                samples.awayTick = samples.lastTick;
                samples.awayPath = samples.path;
            }
            JsonObject escape = state.has("escape") && state.get("escape").isJsonObject() ? state.getAsJsonObject("escape") : null;
            if (escape == null || !escape.has("to")) {
                context.waitTick();
                samples.take(context);
                continue;
            }
            JsonArray to = escape.getAsJsonArray("to");
            // The move_away's walk: twice the planned price for each of its checks, as the move_away gives it.
            int priced = (int) Math.ceil(escape.get("ticks").getAsDouble());
            int timeout = Math.max(20, LEGS * 2 * priced);
            int began = context.computeOnClient(c -> c.player.tickCount) - samples.start;
            String id = body.startFlight(to, timeout, WITHIN_S, MAX_DAMAGE);
            samples.acting = true;
            JsonObject done = body.terminal(id, timeout + 60, () -> samples.take(context));
            samples.acting = false;
            // The terminal carries the Body's state as the act ended: away then is away when the flight stopped.
            if (samples.awayTick < 0 && reachesHealth(done) <= MAX_DAMAGE) {
                samples.awayTick = samples.lastTick;
                samples.awayPath = samples.path;
            }
            int ended = context.computeOnClient(c -> c.player.tickCount) - samples.start;
            JsonObject flight = done.has("flight") && done.get("flight").isJsonObject() ? done.getAsJsonObject("flight") : null;
            acts.add(began + "-" + ended + ":" + done.get("reason").getAsString() + (flight == null ? "" : ":" + flight));
            for (int i = 0; i < BETWEEN_ACTS_TICKS && !samples.over(context); i++) {
                context.waitTick();
                samples.take(context);
            }
        }
        double net = Math.hypot(samples.lastX - samples.startX, samples.lastZ - samples.startZ);
        double fleeSpeed = samples.awayTick > 0 ? samples.awayPath / (samples.awayTick / 20.0) : samples.path / (samples.lastTick / 20.0);
        return new Drive(samples.lastTick / 20.0, samples.path, net, samples.startGap, samples.leastGap, samples.endGap,
            samples.startHealth - samples.leastHealth, deaths(server) - deathsBefore, acts, samples.bySecond, samples.actingPath,
            samples.actingTicks / 20.0, fleeSpeed, samples.awayTick < 0 ? -1 : samples.awayTick / 20.0);
    }

    /** The health the state's exposure_here says can reach the Body within its horizon; infinite when it says none. */
    private static double reachesHealth(JsonObject state) {
        if (!state.has("exposure_here") || !state.get("exposure_here").isJsonObject()) return Double.POSITIVE_INFINITY;
        JsonObject here = state.getAsJsonObject("exposure_here");
        return here.has("health_in_horizon") ? here.get("health_in_horizon").getAsDouble() : Double.POSITIVE_INFINITY;
    }

    private static int deaths(TestServerContext server) {
        return server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getStats().getValue(Stats.CUSTOM.get(Stats.DEATHS)));
    }

    private static double round(double value) {
        return Math.round(value * 100) / 100.0;
    }
}
