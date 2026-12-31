package dev.minebot.client.body.gametest;

import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.core.BlockPos;

import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

/** Ordinary walk objectives, sampled from the client as they cross real fluids. */
final class WaterNavigationGameTests {
    private static final int Y = 140;
    private static final int Z = 5;
    private static final int TIMEOUT = 600;

    private WaterNavigationGameTests() {}

    static void acceptance(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        river(context, server, body);
        System.out.println("MINEBOT_WATER PASS river width=8 bank=true");
        leavesOverWater(context, server, body);
        diveChannel(context, server, body);
        lavaCave(context, server, body);
    }

    static void run(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        Sample lake = lake(context, server, body);
        Sample tunnel = tunnel(context, server, body);
        System.out.println("MINEBOT_SWIM speed across=18 lake=" + lake + " tunnel=" + tunnel);
        river(context, server, body);
        bank(context, server, body);
        shore(context, server, body);
        bubbleRise(context, server, body);
        System.out.println("MINEBOT_WATER_NAVIGATION PASS lake=" + lake + " tunnel=" + tunnel);
    }

    /** The watched swim stops on a sampling gap; the following low-air swim can cross the same scope. */
    static void scopeRecovery(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 14, 3);
        fill(server, 1, Y, 1, 14, Y + 2, 7, "water");
        tp(server, 2, Y, Z);
        context.waitFor(c -> c.player.isUnderWater(), 100);
        JsonObject scope = com.google.gson.JsonParser.parseString("""
            {"policy_rev":1,"watch_ms":1000,"region":{"dimension":"minecraft:overworld",
              "lo":[1,140,1],"hi":[14,142,7]}}
            """).getAsJsonObject();
        body.command("setScope", scope, 40);
        JsonObject swim = new JsonObject();
        swim.addProperty("goal", "swim_to");
        swim.addProperty("depth", "submerged");
        swim.add("pos", xyz(13, Y, Z));
        String id = body.startCommand("swim", swim, TIMEOUT);
        context.waitTicks(8);
        try {
            Thread.sleep(1500);
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
            throw new AssertionError("scope sampling fault interrupted", error);
        }
        JsonObject end = body.terminal(id, 200, () -> {});
        JsonObject missed = body.bodyEvent("scopeMissed", 20, () -> {}).getAsJsonObject("data");
        check("scope_changed".equals(string(end, "reason")) && id.equals(string(missed, "action_id"))
            && missed.get("gap_ms").getAsLong() > 1000, "the swim did not stop on the sample gap " + end);

        JsonObject instincts = new JsonObject();
        instincts.addProperty("surface_for_air", false);
        body.command("setInstincts", instincts, 40);
        body.close();
        server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().setAirSupply(90));
        context.waitFor(c -> c.player.isUnderWater() && c.player.getAirSupply() < 100, 60);
        JsonObject result = ConfinedWorkClientGameTest.runProcess(
            context, "session:swimScopeRecovery", "{}", 600, null);
        boolean dry = server.computeOnServer(s -> {
            var player = s.getPlayerList().getPlayers().getFirst();
            return !player.isInWater() && player.onGround() && player.getBlockX() == 0;
        });
        check(result.get("passed").getAsBoolean() && dry, "scope rescue " + result + " server_dry=" + dry);
        System.out.println("MINEBOT_SWIM PASS swimScopeRecovery gap_ms=" + missed.get("gap_ms") + " " + result);
    }

    private static Sample lake(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 20, 2);
        fill(server, 1, Y, 0, 20, Y + 5, 0, "stone");
        fill(server, 1, Y, 8, 20, Y + 5, 8, "stone");
        fill(server, 1, Y, 1, 20, Y + 1, 7, "water");
        tp(server, 0, Y + 2, Z);
        context.waitFor(client -> client.player.onGround() && client.player.getY() == Y + 2, 200);
        BlockPos far = new BlockPos(21, Y + 2, Z);
        String dry = body.startWaterWalk(goal(far), 100, false);
        JsonObject refused = body.awaitCommand(dry, 100);
        check(!"completed".equals(refused.get("status").getAsString()), "dry walk crossed the lake " + refused);
        check(context.computeOnClient(client -> !client.player.isInWater()), "dry walk entered the lake " + refused);
        tp(server, 0, Y + 2, Z);
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == 0, 200);
        Sample sample = swim(context, body, far);
        System.out.println("MINEBOT_SWIM lake across=18 " + sample);
        // With upright controls the same measured stretch took 156 game ticks.
        check(sample.crossingTicks() > 0 && sample.crossingTicks() < 156
            && sample.sprintTicks() > sample.floatTicks() && sample.minAir() > 0,
            "the open lake was not crossed in a swimming pose with air left " + sample);
        return sample;
    }

    private static Sample tunnel(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 31, 3);
        fill(server, 1, Y, 1, 31, Y + 2, 7, "water");
        // Open water for the last five blocks leaves room for a surface approach to the bank.
        fill(server, 1, Y + 3, 1, 26, Y + 3, 7, "stone");
        tp(server, 1, Y, Z);
        context.waitFor(client -> client.player.isUnderWater() && client.player.blockPosition().getX() == 1, 200);
        Sample sample = swim(context, body, new BlockPos(32, Y + 3, Z));
        check(sample.crossingTicks() > 0 && sample.sprintTicks() > 0 && sample.floatTicks() > 0,
            "tunnel did not sprint-swim and switch back to a float " + sample);
        check(sample.minAir() > 0 && sample.minAir() < 300, "tunnel exhausted air or never submerged " + sample);
        return sample;
    }

    private static void river(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 8, 1);
        fill(server, 1, Y, 1, 8, Y, 1, "water");
        context.waitTicks(50); // Allow the source row to run south onto the channel floor.
        tp(server, 1, Y, 4);
        context.waitFor(client -> client.player.isInWater() && client.player.blockPosition().getX() == 1, 200);
        JsonObject state = body.state();
        JsonObject water = state.getAsJsonObject("water_mobility");
        check(water != null && water.getAsJsonArray("current").get(2).getAsDouble() > 0,
            "river current was not observed flowing south " + state);
        check(water.has("exit") && water.has("depth") && water.has("air"), "water facts incomplete " + water);
        // Knee-deep, the river is waded on the ground: the walk is Baritone's
        // and swim() checks it lands on the far bank without editing the basin.
        swim(context, body, new BlockPos(9, Y + 1, 4));
    }

    private static void bank(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 3, 1);
        fill(server, 1, Y, 1, 3, Y, 7, "water");
        tp(server, 3, Y, Z);
        context.waitFor(client -> client.player.isInWater() && client.player.blockPosition().getY() == Y, 200);
        swim(context, body, new BlockPos(4, Y + 1, Z));
    }

    /**
     * move_to across a 4-wide, 2-deep strip of water between two banks: the
     * walk swims the strip with the head out and lands on the far bank. A
     * mover that took the Body at the step into the water and handed it back
     * at the bank left Baritone cancelled every tick, replanning into the water.
     */
    private static void shore(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 4, 2);
        fill(server, 1, Y, 0, 4, Y + 5, 0, "stone");
        fill(server, 1, Y, 8, 4, Y + 5, 8, "stone");
        fill(server, 1, Y, 1, 4, Y + 1, 7, "water");
        tp(server, 0, Y + 2, Z);
        context.waitFor(client -> client.player.onGround() && client.player.getY() == Y + 2, 200);
        boolean[] wet = {false};
        String id = body.startNear(6, Y + 2, Z, 1, TIMEOUT);
        JsonObject terminal = body.terminal(id, TIMEOUT + 40,
            () -> wet[0] |= context.computeOnClient(client -> client.player.isInWater()));
        check("completed".equals(terminal.get("status").getAsString()), "move_to across the strip ended "
            + terminal.get("reason") + " " + terminal);
        check(wet[0], "move_to reached the far bank without swimming the strip " + terminal);
        check(terminal.get("world_edit_count").getAsInt() == 0, "move_to edited the strip " + terminal);
        JsonObject events = terminal.getAsJsonObject("path_events");
        int canceled = events != null && events.has("CANCELED") ? events.get("CANCELED").getAsInt() : 0;
        check(canceled <= 60, "move_to across the strip was cancelled " + canceled + " times " + terminal);
        System.out.println("MINEBOT_WATER_NAVIGATION shore canceled=" + canceled + " reason=" + terminal.get("reason"));
    }

    private static void bubbleRise(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        // The last walk ends where the new bank will be built. Stand above
        // the opposite bank while the bubbles form, outside the new stone.
        tp(server, 0, Y + 5, Z);
        basin(server, 3, 5);
        fill(server, 1, Y, 1, 3, Y + 4, 7, "water");
        fill(server, 1, Y - 1, 1, 3, Y - 1, 7, "soul_sand");
        context.waitTicks(30);
        tp(server, 2, Y + 1, Z);
        context.waitFor(client -> client.player.isInWater() && client.player.blockPosition().getX() == 2, 200);
        BlockPos landing = new BlockPos(4, Y + 5, Z);
        Sample sample = swim(context, body, landing);
        context.waitTick();
        check(server.computeOnServer(s -> {
            var player = s.getPlayerList().getPlayers().getFirst();
            return player.onGround() && !player.isInWater() && landing.equals(player.blockPosition());
        }), "the server did not confirm the bubble landing");
        System.out.println("MINEBOT_WATER_NAVIGATION bubble=" + sample);
    }

    private static void riverPlus40(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 8, 1);
        fill(server, 10, Y - 1, 0, 52, Y - 1, 8, "stone");
        fill(server, 1, Y, 1, 8, Y, 1, "water");
        context.waitTicks(50);
        tp(server, 1, Y, 4);
        context.waitFor(client -> client.player.isInWater() && client.player.blockPosition().getX() == 1, 200);
        String id = body.startWaterWalk(goal(new BlockPos(49, Y, 4)), 1600, true);
        JsonObject terminal = body.terminal(id, 1640, () -> {});
        check("completed".equals(terminal.get("status").getAsString()), "40-block dry road after river failed " + terminal);
        check(context.computeOnClient(client -> client.player.blockPosition().distManhattan(new BlockPos(49, Y, 4)) <= 1),
            "40-block dry road ended away from goal " + terminal);
        System.out.println("MINEBOT_WATER_NAVIGATION river_plus_40 completed=" + terminal.get("reason") + " at=" + terminal.get("position"));
    }

    /** One walk over two rivers with dry ground between and after them. */
    private static void twoRivers(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        fill(server, -1, Y - 2, -2, 60, Y + 6, 10, "air");
        fill(server, -1, Y - 2, 0, 60, Y - 1, 8, "stone");
        fill(server, -1, Y, -1, 60, Y + 3, -1, "stone");
        fill(server, -1, Y, 9, 60, Y + 3, 9, "stone");
        fill(server, 10, Y - 1, 0, 17, Y - 1, 8, "water");
        fill(server, 30, Y - 1, 0, 37, Y - 1, 8, "water");
        context.waitTicks(50);
        tp(server, 2, Y, 4);
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == 2, 200);
        String id = body.startWaterWalk(goal(new BlockPos(50, Y, 4)), 2400, true);
        JsonObject terminal = body.terminal(id, 2440, () -> {});
        check("completed".equals(terminal.get("status").getAsString()), "walk over two rivers failed " + terminal);
        check(context.computeOnClient(client -> client.player.blockPosition().distManhattan(new BlockPos(50, Y, 4)) <= 1),
            "walk over two rivers ended away from goal " + terminal);
        System.out.println("MINEBOT_WATER_NAVIGATION two_rivers completed=" + terminal.get("reason") + " at=" + terminal.get("position"));
    }

    private static void leavesOverWater(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 8, 1);
        fill(server, 1, Y, 1, 8, Y, 1, "water");
        fill(server, 3, Y + 2, 3, 6, Y + 2, 5, "spruce_leaves");
        tp(server, 1, Y, 4);
        context.waitFor(client -> client.player.isInWater(), 200);
        Sample sample = swim(context, body, new BlockPos(9, Y + 1, 4));
        System.out.println("MINEBOT_WATER_NAVIGATION leaves completed crossing=" + sample);
    }

    private static void sealedDiveIsRejected(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        fill(server, -1, Y - 1, 0, 8, Y + 6, 8, "air");
        fill(server, 1, Y - 1, 1, 5, Y - 1, 7, "stone");
        fill(server, 1, Y, 1, 5, Y + 4, 7, "water");
        fill(server, 1, Y + 5, 1, 5, Y + 5, 7, "stone");
        fill(server, 0, Y, 0, 0, Y + 5, 8, "stone");
        fill(server, 6, Y, 0, 6, Y + 5, 8, "stone");
        fill(server, 1, Y, 0, 5, Y + 5, 0, "stone");
        fill(server, 1, Y, 8, 5, Y + 5, 8, "stone");
        tp(server, 2, Y + 3, 4);
        context.waitFor(client -> client.player.isUnderWater(), 200);
        JsonObject params = new JsonObject();
        params.addProperty("goal", "swim_to");
        params.addProperty("depth", "submerged");
        params.add("pos", xyz(4, Y + 3, 4));
        params.addProperty("radius", 0);
        JsonObject terminal = body.command("swim", params, TIMEOUT);
        check(!"completed".equals(terminal.get("status").getAsString()),
            "dive with no ascent route was accepted " + terminal);
        System.out.println("MINEBOT_SWIM PASS sealedDive rejected=" + terminal.get("reason"));
    }

    /** The same floor goal, first through a low passage, then with both shafts capped. */
    private static void diveChannel(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 6, 8);
        fill(server, 1, Y, 1, 6, Y + 6, 7, "water");
        fill(server, 3, Y + 2, 1, 4, Y + 7, 7, "stone");
        JsonObject params = new JsonObject();
        params.addProperty("goal", "swim_to");
        params.addProperty("depth", "submerged");
        params.add("pos", xyz(5, Y, 4));
        params.addProperty("radius", 0);
        // Hold the start cell until the client sees the teleport, even on a slow world load.
        fill(server, 1, Y + 5, 4, 1, Y + 5, 4, "stone");
        tp(server, 1, Y + 6, 4);
        context.waitFor(c -> c.player.isInWater() && !c.player.isUnderWater() && c.player.blockPosition().getY() == Y + 6, 200);
        fill(server, 1, Y + 5, 4, 1, Y + 5, 4, "water");
        int[] minAir = {300};
        String id = body.startCommand("swim", params, TIMEOUT);
        JsonObject open = body.terminal(id, TIMEOUT + 40, () ->
            minAir[0] = Math.min(minAir[0], context.computeOnClient(c -> c.player.getAirSupply())));
        BlockPos feet = context.computeOnClient(c -> c.player.blockPosition());
        check("completed".equals(string(open, "status")) && feet.equals(new BlockPos(5, Y, 4)) && minAir[0] > 0,
            "six-block channel failed feet=" + feet + " air=" + minAir[0] + " " + open);
        fill(server, 1, Y + 7, 1, 6, Y + 7, 7, "stone");
        tp(server, 1, Y + 5, 4);
        server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().setAirSupply(300));
        context.waitFor(c -> c.player.isUnderWater() && c.player.blockPosition().getX() == 1
            && c.level.getBlockState(new BlockPos(5, Y + 7, 4)).is(net.minecraft.world.level.block.Blocks.STONE), 200);
        JsonObject closed = body.command("swim", params, TIMEOUT);
        check("swim_route_not_found".equals(string(closed, "reason")), "capped channel " + closed);
        System.out.println("MINEBOT_SWIM PASS diveChannel y=146->" + feet.getY() + " minAir=" + minAir[0]
            + " open=" + open.get("reason") + " sealed=" + closed.get("reason"));
    }

    private static void lavaCave(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 8, 2);
        fill(server, -1, Y + 5, 0, 10, Y + 5, 8, "stone");
        fill(server, 1, Y, 1, 8, Y + 1, 7, "water");
        fill(server, 5, Y, 3, 5, Y + 1, 3, "stone");
        // Install the source last. Vanilla's strict placement skips the initial
        // neighbour updates that turn touching water and lava into obsidian.
        fill(server, 4, Y + 1, 2, 6, Y + 1, 3, "stone");
        context.waitTicks(60);
        BlockPos lava = new BlockPos(5, Y + 1, 3);
        server.runCommand("setblock 5 " + (Y + 1) + " 3 minecraft:lava strict");
        tp(server, 1, Y, 4);
        context.waitFor(c -> c.player.isUnderWater() && c.level.getFluidState(lava).is(net.minecraft.tags.FluidTags.LAVA)
            && c.level.getFluidState(lava.south()).is(net.minecraft.tags.FluidTags.WATER), 200);
        BlockPos goal = new BlockPos(9, Y + 2, 4);
        int[] closest = {Integer.MAX_VALUE};
        String id = body.startWaterWalk(goal(goal), TIMEOUT, true);
        JsonObject terminal = body.terminal(id, TIMEOUT + 40, () -> {
            int distance = context.computeOnClient(c -> {
                check(!c.player.isOnFire() && !c.player.isInLava(), "burned in the cave");
                check(c.level.getFluidState(lava).is(net.minecraft.tags.FluidTags.LAVA), "lava disappeared");
                return c.player.blockPosition().distManhattan(lava);
            });
            closest[0] = Math.min(closest[0], distance);
        });
        check("completed".equals(string(terminal, "status")) && closest[0] > 1 && closest[0] < Integer.MAX_VALUE
            && context.computeOnClient(c -> c.player.blockPosition().equals(goal) && !c.player.isOnFire()),
            "unsafe cave exit distance=" + closest[0] + " " + terminal);
        System.out.println("MINEBOT_WATER_NAVIGATION PASS lavaCave up=2 closest=" + closest[0] + " fire=false " + terminal.get("reason"));
    }

    /** The swim tool's water goals, each ended by its own predicate. */
    static void goals(ClientGameTestContext context, TestServerContext server, BodyIpc body, String only) {
        if (only.equals("diveChannel")) diveChannel(context, server, body);
        if (only.equals("lavaCave")) lavaCave(context, server, body);
        if (only.equals("riverPlus40")) riverPlus40(context, server, body);
        if (only.equals("twoRivers")) twoRivers(context, server, body);
        if (only.equals("leavesOverWater")) leavesOverWater(context, server, body);
        if (only.equals("sealedDive")) sealedDiveIsRejected(context, server, body);
        if (only.equals("swimSurfaceAndHold")) surfaceAndHold(context, server, body);
        if (only.equals("swimCrossing")) crossing(context, server, body);
        if (only.equals("swimDive")) dive(context, server, body);
        if (only.equals("diveOpenWater")) diveOpenWater(context, server, body);
        if (only.equals("swimDeepPool")) deepPool(context, server, body);
        if (only.equals("swimPursuit")) swimPursuit(context, server, body);
        if (only.equals("swimFlight")) swimFlight(context, server, body);
        if (only.equals("swimExposure")) swimExposure(context, server, body);
        if (only.equals("swimNoBank")) swimNoBank(context, server, body);
        if (only.equals("swimFarBank")) swimFarBank(context, server, body);
        if (only.equals("swimHighRim")) swimHighRim(context, server, body);
        if (only.equals("pillarAfloat")) pillarAfloat(context, server, body);
    }

    /** Longest client tick the swim in the deep pool may take, in wall milliseconds. */
    private static final double DEEP_POOL_TICK_MS = 250;

    /**
     * Eight blocks under the middle of a 24 x 16 x 24 pool, the Body goes
     * ashore to a named bank. The way through that much water is planned on
     * the client thread, where the instincts also tick: no client tick of the
     * swim may take longer than DEEP_POOL_TICK_MS.
     */
    private static void deepPool(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        fill(server, -3, Y - 1, -3, 28, Y + 15, 28, "stone");
        fill(server, -3, Y + 16, -3, 28, Y + 20, 28, "air");
        fill(server, 1, Y, 1, 24, Y + 15, 24, "water");
        tp(server, 12, Y + 7, 12);
        context.waitFor(client -> client.player.isUnderWater() && client.player.getBlockX() == 12, 200);
        context.waitTicks(5);
        JsonObject params = new JsonObject();
        params.addProperty("goal", "go_ashore");
        params.add("pos", xyz(-1, Y + 16, 12));
        params.addProperty("radius", 1);
        TickClock.start(context);
        JsonObject result = body.command("swim", params, 1200);
        TickClock.Reading clock = TickClock.stop(context);
        System.out.println("MINEBOT_SWIM deepPool ticks=" + clock.ticks() + " longest_tick_ms=" + clock.longestTickMs()
            + " longest_gap_ms=" + clock.longestGapMs() + " reason=" + string(result, "reason"));
        check("completed".equals(string(result, "status")) && "ashore".equals(string(result, "reason")),
            "deep pool swim did not go ashore " + result);
        check(clock.longestTickMs() < DEEP_POOL_TICK_MS, "a client tick of the deep pool swim took "
            + clock.longestTickMs() + " ms " + result);
        System.out.println("MINEBOT_SWIM PASS swimDeepPool longest_tick_ms=" + clock.longestTickMs()
            + " at " + result.get("position"));
    }

    /**
     * From the floor of a pool beside a bank the Body can climb onto, surfacing
     * holds the head in the air for hold_s and never goes ashore.
     */
    private static void surfaceAndHold(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 6, 4);
        fill(server, 1, Y, 1, 6, Y + 3, 7, "water");
        tp(server, 1, Y, Z);
        context.waitFor(client -> client.player.isUnderWater() && client.player.blockPosition().getX() == 1, 200);
        JsonObject params = new JsonObject();
        params.addProperty("goal", "surface_and_hold");
        params.addProperty("hold_s", 5);
        boolean[] landed = {false};
        int[] headOutTicks = {0};
        String id = body.startCommand("swim", params, TIMEOUT);
        JsonObject terminal = body.terminal(id, TIMEOUT + 40, () -> {
            boolean[] pose = context.computeOnClient(client -> new boolean[] {
                client.player.onGround() && !client.player.isInWater(), !client.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER)});
            landed[0] |= pose[0];
            if (pose[1]) headOutTicks[0]++;
        });
        check("completed".equals(terminal.get("status").getAsString()) && "head_in_air".equals(terminal.get("reason").getAsString()),
            "surface_and_hold ended " + terminal.get("reason") + " " + terminal);
        check(!landed[0], "surface_and_hold went ashore " + terminal);
        check(terminal.get("in_water").getAsBoolean() && terminal.get("head_in_air").getAsBoolean() && terminal.get("shore").isJsonArray(),
            "surface_and_hold did not end afloat with the shore said " + terminal);
        check(headOutTicks[0] >= 90, "the head was out only " + headOutTicks[0] + " ticks of a 5 s hold " + terminal);
        System.out.println("MINEBOT_SWIM PASS swimSurfaceAndHold head_out_ticks=" + headOutTicks[0] + " at " + terminal.get("position"));
    }

    /** Measure both strokes with ordinary air, no effects and no underwater breathing spaces. */
    private static void diveOpenWater(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty normal");
        server.runCommand("gamerule minecraft:natural_health_regeneration false");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("clear @p");
        server.runCommand("effect clear @p");
        basin(server, 12, 27);
        fill(server, 1, Y, 1, 12, Y + 26, 7, "water");
        for (int attempt = 0; attempt < 6; attempt++) {
            int depth = attempt == 0 ? 10 : attempt == 1 ? 16 : 24;
            boolean offset = attempt == 2, reserve = attempt == 3, hungry = attempt == 5, roof = attempt == 4;
            int x = offset ? 7 : 5, z = offset ? Z - 3 : Z;
            if (hungry) server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().getFoodData().setFoodLevel(6));
            tp(server, 5, Y + 26, Z);
            context.waitFor(c -> c.player.isInWater() && !c.player.isUnderWater() && c.player.getAirSupply() == 300, 200);
            JsonObject dive = new JsonObject();
            dive.addProperty("goal", "dive");
            dive.add("pos", xyz(x, Y + 26 - depth, z));
            dive.addProperty("keep_air_s", reserve ? 5 : 1);
            dive.addProperty("radius", 1);
            int[] air = {300};
            double[] lowest = {Y + 27.0};
            boolean[] closed = {false};
            Runnable read = () -> {
                context.runOnClient(c -> {
                    air[0] = Math.min(air[0], c.player.getAirSupply());
                    lowest[0] = Math.min(lowest[0], c.player.getY());
                });
                if (roof && !closed[0] && lowest[0] < Y + 20) {
                    fill(server, x, Y + 27, z, x, Y + 27, z, "stone");
                    closed[0] = true;
                }
            };
            long start = context.computeOnClient(c -> c.level.getGameTime());
            JsonObject down = body.terminal(body.startCommand("swim", dive, TIMEOUT), TIMEOUT + 40, read);
            long turn = context.computeOnClient(c -> c.level.getGameTime());
            double bottom = context.computeOnClient(c -> c.player.getY());
            int left = context.computeOnClient(c -> c.player.getAirSupply());
            JsonObject hold = new JsonObject();
            hold.addProperty("goal", "surface_and_hold");
            hold.addProperty("hold_s", 0.5);
            JsonObject up = body.terminal(body.startCommand("swim", hold, TIMEOUT), TIMEOUT + 40, read);
            long end = context.computeOnClient(c -> c.level.getGameTime());
            float hp = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getHealth());
            System.out.println("MINEBOT_SWIM depth=" + depth + " down=" + string(down, "reason")
                + " feet=" + bottom + " low=" + lowest[0] + " downTicks=" + (turn - start)
                + " air=" + left + " up=" + string(up, "reason") + " upTicks=" + (end - turn)
                + " least=" + air[0] + " hp=" + hp + " budget=" + down.get("dive_budget") + " hungry=" + hungry);
            JsonObject budget = down.getAsJsonObject("dive_budget");
            check(budget != null && budget.get("extra_reserve_s").getAsDouble() == (reserve ? 5 : 1), "missing dive budget");
            if (roof) {
                fill(server, x, Y + 27, z, x, Y + 27, z, "air");
                check(closed[0] && lowest[0] > Y + 12, "kept diving after the planned exit closed");
            } else if (reserve || hungry) {
                check(!"arrived".equals(string(down, "reason")) && lowest[0] > Y + 12, "used sprint budget without air or food");
            } else {
                check("arrived".equals(string(down, "reason")) && bottom < Y + 28 - depth, "missed the underwater goal");
                check(budget.has("planned_ascent_s") && budget.get("planned_ascent_s").getAsDouble() > 0,
                    "lost planned ascent");
            }
            check(hp == 20 && air[0] >= 20 && "head_in_air".equals(string(up, "reason")), "did not get air in time");
        }
        System.out.println("MINEBOT_SWIM PASS diveOpenWater");
    }

    /**
     * From the top of a 6-deep pool the Body dives 4 blocks and ends there
     * submerged. A second dive to the floor is broken off by the air instinct
     * when the air is low: the swim run does not hold breathing off.
     */
    private static void dive(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 6, 7);
        fill(server, 1, Y, 1, 6, Y + 5, 7, "water");
        tp(server, 3, Y + 5, Z);
        context.waitFor(client -> client.player.isInWater() && !client.player.isUnderWater(), 200);
        context.waitTicks(10);
        JsonObject params = new JsonObject();
        params.addProperty("goal", "dive");
        params.addProperty("dive_depth", 4);
        params.addProperty("keep_air_s", 3);
        JsonObject terminal = body.command("swim", params, TIMEOUT);
        BlockPos feet = context.computeOnClient(client -> client.player.blockPosition());
        check("completed".equals(terminal.get("status").getAsString()) && "arrived".equals(terminal.get("reason").getAsString()),
            "dive ended " + terminal.get("reason") + " " + terminal);
        check(!terminal.get("head_in_air").getAsBoolean() && Math.abs(feet.getY() - (Y + 1)) <= 1,
            "dive did not end submerged near y " + (Y + 1) + ": feet " + feet + " " + terminal);

        JsonObject floor = new JsonObject();
        floor.addProperty("goal", "swim_to");
        floor.addProperty("depth", "submerged");
        floor.add("pos", xyz(6, Y, 7));
        floor.addProperty("radius", 0);
        String id = body.startCommand("swim", floor, TIMEOUT);
        context.waitTicks(5);
        server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().setAirSupply(60));
        boolean[] headOut = {false};
        JsonObject second = body.terminal(id, TIMEOUT + 40, () -> {
            if (context.computeOnClient(client -> !client.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER))) headOut[0] = true;
        });
        JsonObject last = body.state().getAsJsonObject("instinct").get("last") instanceof JsonObject ended ? ended : new JsonObject();
        check(headOut[0] && "surface".equals(string(last, "kind")) && "cleared".equals(string(last, "outcome")),
            "the air instinct did not breathe during the swim run: head out=" + headOut[0] + " last instinct=" + last + " " + second);
        check("completed".equals(second.get("status").getAsString()),
            "the swim to the floor did not go on after breathing: " + second.get("reason") + " " + second);
        System.out.println("MINEBOT_SWIM PASS swimDive feet=" + feet + " second=" + second.get("reason"));
    }

    /** A dry bank, surface one cell below. Name a water cell and then the
     * opposite bank. Neither request may settle for the starting shore. */
    static void fromBank(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 24, 3);
        fill(server, 1, Y, 1, 24, Y + 2, 7, "water");
        for (String goal : new String[]{"swim_to", "go_ashore"}) {
            tp(server, 0, Y + 3, Z);
            context.waitFor(c -> c.player.onGround() && !c.player.isInWater() && c.player.getBlockX() == 0, 150);
            JsonObject params = new JsonObject();
            boolean shore = goal.equals("go_ashore");
            params.addProperty("goal", goal);
            params.add("pos", shore ? xyz(25, Y + 3, Z) : xyz(20, Y + 2, Z));
            params.addProperty("radius", shore ? 0 : 1);
            JsonObject result = body.command("swim", params, TIMEOUT);
            JsonObject swim = result.getAsJsonObject("navigation").getAsJsonObject("swim");
            check("completed".equals(string(result, "status")) && result.get("dry_stand").getAsBoolean() == shore
                && result.get("in_water").getAsBoolean() != shore && swim.get("entered_water").getAsBoolean()
                && swim.get("sprint_swim_ticks").getAsInt() > 0 && context.computeOnClient(c -> shore
                    ? c.player.blockPosition().equals(new BlockPos(25, Y + 3, Z))
                    : c.player.blockPosition().distSqr(new BlockPos(20, Y + 2, Z)) <= 1),
                "swim from dry bank failed: " + result);
            System.out.println("MINEBOT_SWIM PASS fromBank " + goal + " at=" + result.get("position") + " " + swim);
        }
        // A drop of two into water is not an ordinary step off the bank.
        fill(server, -1, Y + 3, 0, 0, Y + 3, 8, "stone");
        tp(server, 0, Y + 4, Z);
        context.waitFor(c -> c.player.onGround() && c.player.getBlockX() == 0 && c.player.getBlockY() == Y + 4, 150);
        JsonObject params = new JsonObject();
        params.addProperty("goal", "swim_to");
        params.add("pos", xyz(20, Y + 2, Z));
        JsonObject result = body.command("swim", params, TIMEOUT);
        check("failed".equals(string(result, "status")) && result.get("dry_stand").getAsBoolean()
            && !result.getAsJsonObject("navigation").getAsJsonObject("swim").get("entered_water").getAsBoolean(),
            "stepped off a high bank: " + result);
        System.out.println("MINEBOT_SWIM PASS highBank " + result.get("reason"));
    }

    /** A loaded shore beyond the local water search. No coordinates are supplied. */
    private static void swimFarBank(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        fill(server, -52, Y - 1, -52, 52, Y - 1, 52, "stone");
        fill(server, -52, Y, -52, 52, Y + 1, 52, "stone");
        fill(server, -51, Y, -51, 49, Y + 1, 51, "water");
        tp(server, 0, Y + 1, 0);
        context.waitFor(c -> c.player.isInWater() && c.player.getBlockX() == 0
            && c.level.getBlockState(new BlockPos(50, Y + 1, 0)).is(net.minecraft.world.level.block.Blocks.STONE), 200);
        JsonObject params = new JsonObject();
        params.addProperty("goal", "go_ashore");
        int[] sample = {0, 300};
        String id = body.startCommand("swim", params, 700);
        JsonObject result = body.terminal(id, 740, () -> context.computeOnClient(c -> {
            if (c.player.isSprinting() && c.player.isSwimming()) sample[0]++;
            sample[1] = Math.min(sample[1], c.player.getAirSupply());
            return true;
        }));
        check("ashore".equals(string(result, "reason")) && result.get("dry_stand").getAsBoolean()
            && context.computeOnClient(c -> c.player.onGround() && !c.player.isInWater() && c.player.getBlockX() >= 50),
            "open crossing did not reach the bank " + result);
        check(sample[0] > 0 && sample[1] > 0, "no sprint swim with air left " + result);
        System.out.println("MINEBOT_SWIM PASS swimFarBank swim_samples=" + sample[0] + " min_air=" + sample[1]
            + " at=" + result.get("position") + " " + result.getAsJsonObject("navigation").get("swim"));
    }

    /** The top of this high wall can be seen, but the water has no exit. */
    private static void swimHighRim(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 9, 6);
        fill(server, 1, Y, 1, 9, Y + 2, 7, "water");
        tp(server, 4, Y + 2, Z);
        context.waitFor(c -> c.player.isInWater() && c.player.getBlockX() == 4, 200);
        JsonObject params = new JsonObject();
        params.addProperty("goal", "go_ashore");
        JsonObject result = body.command("swim", params, 500);
        check("failed".equals(string(result, "status")) && "no_path_ashore".equals(string(result, "reason"))
            && result.get("in_water").getAsBoolean() && !result.get("dry_stand").getAsBoolean(),
            "unreachable bank held the swim " + result);
        System.out.println("MINEBOT_SWIM PASS swimHighRim reason=" + result.get("reason"));
    }

    /** At the centre of a column, afloat, the Body has no ground to jump from. */
    private static void pillarAfloat(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 9, 6);
        fill(server, 1, Y, 1, 9, Y + 5, 7, "water");
        server.runCommand("give @p minecraft:cobblestone 3");
        tp(server, 4, Y + 5, Z);
        context.waitFor(c -> c.player.isInWater() && !c.player.isUnderWater() && c.player.getBlockX() == 4, 200);
        JsonObject params = new JsonObject();
        params.addProperty("blocks", 3);
        com.google.gson.JsonArray materials = new com.google.gson.JsonArray();
        materials.add("cobblestone");
        params.add("scaffold_blocks", materials);
        JsonObject result = body.command("pillarUp", params, 500);
        check("failed".equals(string(result, "status")) && ("under_water".equals(string(result, "reason"))
                || "no_footing_in_water".equals(string(result, "reason")))
            && result.getAsJsonObject("pillar").get("raised").getAsInt() == 0
            && result.get("elapsed_ms").getAsLong() < 10_000,
            "pillar stayed afloat " + result);
        System.out.println("MINEBOT_SWIM PASS pillarAfloat reason=" + result.get("reason"));
    }

    /** A walk to land behind a high rim. Full air does not open a way out. */
    private static void swimNoBank(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 9, 6);
        fill(server, 1, Y, 1, 9, Y + 2, 7, "water");
        tp(server, 4, Y + 2, Z);
        context.waitFor(c -> c.player.isInWater() && c.player.getBlockX() == 4, 200);
        String id = body.startNear(10, Y + 6, Z, 1, TIMEOUT);
        JsonObject result = body.terminal(id, TIMEOUT + 40, () -> {});
        JsonObject swim = result.getAsJsonObject("navigation").getAsJsonObject("swim");
        check("swim_route_not_found".equals(string(result, "reason"))
            && result.get("oxygen").getAsInt() == context.computeOnClient(c -> c.player.getMaxAirSupply())
            && swim.get("air_stops").getAsInt() <= 1, "full-air bank search " + result);
        System.out.println("MINEBOT_SWIM PASS swimNoBank reason=" + result.get("reason") + " " + swim);
    }

    /** Same creature, same water, different equipment and access to the player. */
    private static void swimExposure(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 15, 5);
        fill(server, 1, Y, 1, 15, Y + 4, 7, "water");
        server.runCommand("difficulty normal");
        server.runCommand("time set midnight");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        fill(server, 9, Y + 3, Z, 9, Y + 3, Z, "stone");
        tp(server, 9, Y + 4, Z);
        context.waitFor(c -> c.player.isInWater() && c.player.getBlockX() == 9, 200);
        server.runCommand("summon minecraft:drowned 3.5 " + (Y + 1) + " " + (Z + .5)
            + " {PersistenceRequired:1b,NoAI:1b,NoGravity:1b,IsBaby:0b,Tags:[swimmer]}");
        String replace = "item replace entity @e[tag=swimmer] weapon.mainhand with minecraft:";
        server.runCommand(replace + "air");
        context.waitFor(c -> !c.level.getEntitiesOfClass(net.minecraft.world.entity.monster.zombie.Drowned.class,
            c.player.getBoundingBox().inflate(16)).isEmpty(), 100);
        String id = context.computeOnClient(c -> c.level.getEntitiesOfClass(
            net.minecraft.world.entity.monster.zombie.Drowned.class, c.player.getBoundingBox().inflate(16))
            .getFirst().getStringUUID());
        expectWaterSource(context, body, id, "melee");
        server.runCommand(replace + "trident");
        expectWaterSource(context, body, id, "trident");
        server.runCommand(replace + "air");
        expectWaterSource(context, body, id, "melee");
        fill(server, 6, Y, 0, 6, Y + 6, 8, "stone");
        expectWaterSource(context, body, id, "blocked");
        System.out.println("MINEBOT_SWIM PASS swimExposure");
    }

    private static void expectWaterSource(ClientGameTestContext context, BodyIpc body, String id, String expected) {
        JsonObject exposure = null;
        for (int i = 0; i < 10; i++) {
            context.waitTicks(5);
            JsonObject state = body.state();
            exposure = state.getAsJsonObject("exposure_here");
            if (exposure == null) continue;
            String seen = "blocked";
            for (var element : exposure.getAsJsonArray("sources")) {
                var source = element.getAsJsonObject();
                if (!id.equals(string(source, "id")) || !source.get("earliest_s").isJsonPrimitive()) continue;
                if ("melee".equals(string(source, "way"))) {
                    check("swim".equals(string(source, "via")) && source.get("earliest_s").getAsDouble() > 0
                        && source.get("health").getAsDouble() > 0, "missing swimming route " + source);
                    seen = "melee";
                } else seen = string(source, "ranged_type");
            }
            if (expected.equals(seen)) {
                System.out.println("MINEBOT_SWIM source " + expected + " " + exposure);
                return;
            }
        }
        throw new AssertionError("expected swimming threat " + expected + " got " + exposure);
    }

    /** Outrun a live pursuer, then exercise a turn while under ranged threat. */
    private static void swimFlight(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 31, 5);
        fill(server, 1, Y, 1, 31, Y + 4, 7, "water");
        server.runCommand("difficulty normal");
        server.runCommand("time set midnight");
        tp(server, 6, Y + 4, Z);
        context.waitFor(c -> c.player.isInWater() && c.player.getBlockX() == 6, 200);
        server.runCommand("summon minecraft:drowned 2.5 " + (Y + 3) + " " + (Z + .5)
            + " {PersistenceRequired:1b,IsBaby:0b,CanPickUpLoot:0b}");
        server.runCommand("item replace entity @e[type=minecraft:drowned] weapon.mainhand with minecraft:air");
        context.waitFor(c -> !c.level.getEntitiesOfClass(net.minecraft.world.entity.monster.zombie.Drowned.class,
            c.player.getBoundingBox().inflate(16)).isEmpty(), 100);
        context.waitTicks(10);
        int[] sprint = {0}, air = {300};
        double[] gap = {Double.NaN, Double.NaN};
        Runnable sample = () -> context.computeOnClient(c -> {
            if (c.player.isSwimming() && c.player.isSprinting()) sprint[0]++;
            air[0] = Math.min(air[0], c.player.getAirSupply());
            var mobs = c.level.getEntitiesOfClass(net.minecraft.world.entity.monster.zombie.Drowned.class,
                c.player.getBoundingBox().inflate(48));
            if (!mobs.isEmpty()) {
                gap[1] = c.player.distanceTo(mobs.getFirst());
                if (!Double.isFinite(gap[0])) gap[0] = gap[1];
            }
            return true;
        });
        sample.run();
        int began = context.computeOnClient(c -> c.player.tickCount);
        String id = body.startFlight(xyz(11, Y + 4, Z), 240, 10.0, 0.0);
        JsonObject result = body.terminal(id, 300, sample);
        int ticks = context.computeOnClient(c -> c.player.tickCount) - began;
        System.out.println("MINEBOT_SWIM flight gap_before=" + gap[0] + " gap_after=" + gap[1] + " ticks=" + ticks
            + " sprint_samples=" + sprint[0] + " min_air=" + air[0] + " end=" + result.get("reason")
            + " at=" + result.get("position") + " flight=" + result.get("flight"));
        check(result.has("flight") && "completed".equals(string(result, "status"))
            && !result.getAsJsonObject("flight").getAsJsonArray("legs").isEmpty()
            && "away".equals(string(result.getAsJsonObject("flight"), "ended")),
            "the swimming retreat did not finish clear of the pursuer");
        check(gap[1] > gap[0] && sprint[0] > 0 && air[0] > 0 && result.get("health").getAsDouble() > 0,
            "the swimming retreat did not gain distance with air left");
        server.runCommand("kill @e[type=minecraft:drowned]");
        tp(server, 6, Y + 4, Z);
        context.waitFor(c -> c.player.isInWater() && c.player.getBlockX() == 6, 200);
        server.runCommand("summon minecraft:skeleton 0.5 " + (Y + 5) + " " + (Z + .5)
            + " {PersistenceRequired:1b,CanPickUpLoot:0b}");
        server.runCommand("item replace entity @e[type=minecraft:skeleton] weapon.mainhand with minecraft:bow");
        context.waitFor(c -> !c.level.getEntities(c.player, c.player.getBoundingBox().inflate(16),
            e -> e.getType() == net.minecraft.world.entity.EntityType.SKELETON
                && e instanceof net.minecraft.world.entity.LivingEntity living
                && living.getMainHandItem().is(net.minecraft.world.item.Items.BOW)).isEmpty(), 100);
        context.waitTicks(10);
        JsonObject state = body.state();
        System.out.println("MINEBOT_SWIM before_turn exposure=" + state.get("exposure_here")
            + " escape=" + state.get("escape"));
        int[] beyond = {0};
        String second = body.startFlight(xyz(11, Y + 4, Z), 240, 10.0, 0.0);
        JsonObject turn = body.terminal(second, 300, () -> context.computeOnClient(c -> {
            if (c.player.getBlockX() > 11 && c.player.isSwimming() && c.player.isSprinting()) beyond[0]++;
            return true;
        }));
        System.out.println("MINEBOT_SWIM turn sprint_beyond=" + beyond[0] + " end=" + turn.get("reason")
            + " at=" + turn.get("position") + " flight=" + turn.get("flight"));
        var legs = turn.getAsJsonObject("flight").getAsJsonArray("legs");
        check(!legs.isEmpty() && legs.get(0).getAsJsonObject().get("health_in_within_s").getAsDouble() > 0,
            "the water flight ended at the first waypoint under ranged threat");
        check(beyond[0] > 0 && turn.get("health").getAsDouble() > 0
            && "completed".equals(string(turn, "status")),
            "the next leg did not swim past the first goal and finish alive");
        System.out.println("MINEBOT_SWIM PASS swimFlight");
    }

    /** A horizontal retreat and a melee approach in the same open water.
     * Sample the actual player pose and the target's server health. */
    private static void swimPursuit(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        basin(server, 24, 5);
        fill(server, 1, Y, 1, 24, Y + 4, 7, "water");
        server.runCommand("difficulty normal");
        server.runCommand("time set midnight");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p weapon.mainhand with minecraft:stone_sword");
        tp(server, 2, Y + 4, Z);
        context.waitFor(c -> c.player.isInWater() && c.player.getBlockX() == 2, 200);
        server.runCommand("summon minecraft:drowned 2.5 " + (Y + 3) + " " + (Z + .5)
            + " {PersistenceRequired:1b,NoGravity:1b,NoAI:1b,Silent:1b,IsBaby:0b}");
        context.waitFor(c -> !c.level.getEntitiesOfClass(net.minecraft.world.entity.monster.zombie.Drowned.class,
            c.player.getBoundingBox().inflate(24)).isEmpty(), 100);
        var target = context.computeOnClient(c -> c.level.getEntitiesOfClass(
            net.minecraft.world.entity.monster.zombie.Drowned.class, c.player.getBoundingBox().inflate(24))
            .getFirst().getUUID());
        int[] swimming = {0}, minAir = {300};
        Runnable sample = () -> context.computeOnClient(c -> {
            if (c.player.isSwimming() && c.player.isSprinting()) swimming[0]++;
            minAir[0] = Math.min(minAir[0], c.player.getAirSupply());
            return true;
        });
        long begin = context.computeOnClient(c -> c.level.getGameTime());
        String retreat = body.startNear(20, Y + 4, Z, 0, TIMEOUT);
        JsonObject end = body.terminal(retreat, TIMEOUT + 40, sample);
        long ticks = context.computeOnClient(c -> c.level.getGameTime()) - begin;
        System.out.println("MINEBOT_SWIM retreat ticks=" + ticks + " sprint_samples=" + swimming[0]
            + " min_air=" + minAir[0] + " end=" + end.get("reason") + " at=" + end.get("position"));
        check("completed".equals(string(end, "status")) && swimming[0] > 0 && minAir[0] > 0,
            "water retreat lacked a sprint or never reached the target");
        swimming[0] = 0;
        JsonObject fight = new JsonObject();
        fight.addProperty("target_id", target.toString());
        fight.addProperty("style", "fight");
        fight.addProperty("sweep", false);
        fight.addProperty("disengage_health", 0);
        begin = context.computeOnClient(c -> c.level.getGameTime());
        String work = body.startCommand("engageEntity", fight, TIMEOUT);
        JsonObject fought = body.terminal(work, TIMEOUT + 40, sample);
        ticks = context.computeOnClient(c -> c.level.getGameTime()) - begin;
        boolean killed = server.computeOnServer(s -> {
            var entity = s.overworld().getEntity(target);
            return entity == null || !entity.isAlive();
        });
        System.out.println("MINEBOT_SWIM pursuit ticks=" + ticks + " sprint_samples=" + swimming[0]
            + " min_air=" + minAir[0] + " end=" + fought.get("reason") + " at=" + fought.get("position")
            + " attacks=" + fought.get("attacks") + " killed=" + killed);
        check(killed && "killed".equals(string(fought, "reason")) && swimming[0] > 0 && minAir[0] > 0,
            "water pursuit failed to swim into range and finish");
        System.out.println("MINEBOT_SWIM PASS swimPursuit");
    }

    /** One request, starting underwater, across more surface than fits in a local search. */
    private static void crossing(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        fill(server, -40, Y - 1, -25, 40, Y + 4, 25, "stone");
        fill(server, -39, Y + 2, -24, 39, Y + 4, 24, "air");
        fill(server, -39, Y, -24, 39, Y + 1, 24, "water");
        tp(server, -34, Y, -17);
        context.waitFor(client -> client.player.isUnderWater() && client.player.getBlockX() == -34, 200);
        JsonObject params = new JsonObject();
        params.addProperty("goal", "swim_to");
        params.addProperty("depth", "surface");
        params.add("pos", xyz(34, Y + 1, 17));
        params.addProperty("radius", 1);
        int[] observed = {0, 300};
        long start = context.computeOnClient(c -> c.level.getGameTime());
        String id = body.startCommand("swim", params, 1200);
        JsonObject result = body.terminal(id, 1240, () -> context.computeOnClient(c -> {
            if (c.player.isSwimming() && c.player.isSprinting()) observed[0]++;
            observed[1] = Math.min(observed[1], c.player.getAirSupply());
            return true;
        }));
        long elapsed = context.computeOnClient(c -> c.level.getGameTime()) - start;
        System.out.println("MINEBOT_SWIM crossing ticks=" + elapsed + " swim_samples=" + observed[0]
            + " min_air=" + observed[1] + " end=" + result.get("reason") + " at=" + result.get("position"));
        check(observed[0] > 0 && observed[1] > 0, "no sprint crossing with air left");
        check("completed".equals(string(result, "status")) && result.get("head_in_air").getAsBoolean()
            && result.get("in_water").getAsBoolean(), "surface crossing failed " + result);
        check(context.computeOnClient(client -> client.player.blockPosition().distSqr(new BlockPos(34, Y + 1, 17)) <= 1),
            "partial crossing reported as arrival " + result);
        System.out.println("MINEBOT_SWIM PASS swimCrossing " + result.get("position"));
    }

    private static String string(JsonObject object, String key) {
        return object.has(key) && object.get(key).isJsonPrimitive() ? object.get(key).getAsString() : null;
    }

    private static com.google.gson.JsonArray xyz(int x, int y, int z) {
        com.google.gson.JsonArray array = new com.google.gson.JsonArray();
        array.add(x);
        array.add(y);
        array.add(z);
        return array;
    }

    private record Pose(double x, long tick, int air) {}
    private record Sample(long crossingTicks, int minAir, int sprintTicks, int floatTicks, int currentTicks, int bubbleTicks) {}

    private static Sample swim(ClientGameTestContext context, BodyIpc body, BlockPos goal) {
        long[] ticks = {-1, -1};
        int[] minAir = {Integer.MAX_VALUE};
        java.util.ArrayDeque<String> trail = new java.util.ArrayDeque<>();
        String id = body.startWaterWalk(goal(goal), TIMEOUT, true);
        JsonObject terminal = body.terminal(id, TIMEOUT + 40, () -> {
            Pose pose = context.computeOnClient(client -> new Pose(client.player.getX(),
                client.level.getGameTime(), client.player.getAirSupply()));
            if (ticks[0] < 0 && pose.x() >= 2.5) ticks[0] = pose.tick();
            if (ticks[1] < 0 && pose.x() >= 20.5) ticks[1] = pose.tick();
            minAir[0] = Math.min(minAir[0], pose.air());
            trail.addLast(context.computeOnClient(client -> String.format("%.2f,%.2f,%.2f jump=%s up=%s eye_wet=%s",
                client.player.getX(), client.player.getY(), client.player.getDeltaMovement().y,
                client.options.keyJump.isDown(), client.options.keyUp.isDown(), client.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER))));
            if (trail.size() > 12) trail.removeFirst();
        });
        check("completed".equals(terminal.get("status").getAsString()), "wet walk to " + goal + " ended "
            + terminal.get("reason") + " last poses " + trail + " " + terminal);
        check(context.computeOnClient(client -> client.player.blockPosition().equals(goal) && client.player.onGround()
            && !client.player.isInWater() && !client.player.isUnderWater()), "wet walk did not land on the bank " + terminal);
        check(terminal.get("water_mobility").isJsonNull(), "wet facts survived landing " + terminal);
        check(terminal.get("world_edit_count").getAsInt() == 0, "wet walk edited the basin " + terminal);
        // A walk waded on the ground is Baritone's, with no swim facts: zeros then.
        JsonObject navigation = terminal.getAsJsonObject("navigation");
        JsonObject swim = navigation != null && navigation.has("swim") ? navigation.getAsJsonObject("swim") : new JsonObject();
        for (String key : java.util.List.of("sprint_swim_ticks", "float_ticks", "current_ticks", "ride_bubble_ticks"))
            if (!swim.has(key)) swim.addProperty(key, 0);
        return new Sample(ticks[1] < 0 ? -1 : ticks[1] - ticks[0], minAir[0], swim.get("sprint_swim_ticks").getAsInt(),
            swim.get("float_ticks").getAsInt(), swim.get("current_ticks").getAsInt(), swim.get("ride_bubble_ticks").getAsInt());
    }

    private static void basin(TestServerContext server, int length, int depth) {
        fill(server, -1, Y - 1, 0, 33, Y + 6, 8, "air");
        fill(server, -1, Y - 1, 0, length + 2, Y - 1, 8, "stone");
        fill(server, -1, Y, 0, 0, Y + depth - 1, 8, "stone");
        fill(server, length + 1, Y, 0, length + 2, Y + depth - 1, 8, "stone");
        fill(server, 1, Y, 0, length, Y + depth - 1, 0, "stone");
        fill(server, 1, Y, 8, length, Y + depth - 1, 8, "stone");
    }

    private static String goal(BlockPos pos) {
        return "block:" + pos.getX() + ":" + pos.getY() + ":" + pos.getZ();
    }

    private static void tp(TestServerContext server, int x, int y, int z) {
        server.runCommand("tp @p " + (x + 0.5) + " " + y + " " + (z + 0.5));
    }

    private static void fill(TestServerContext server, int x1, int y1, int z1, int x2, int y2, int z2, String block) {
        server.runCommand("fill " + x1 + " " + y1 + " " + z1 + " " + x2 + " " + y2 + " " + z2 + " minecraft:" + block);
    }
}
