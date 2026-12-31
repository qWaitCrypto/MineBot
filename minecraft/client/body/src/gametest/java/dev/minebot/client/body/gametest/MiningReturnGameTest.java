package dev.minebot.client.body.gametest;

import baritone.api.BaritoneAPI;
import baritone.api.event.events.PathEvent;
import baritone.api.event.listener.AbstractGameEventListener;
import baritone.api.pathing.goals.GoalComposite;
import baritone.api.utils.interfaces.IGoalRenderPos;
import baritone.pathing.movement.MovementHelper;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.block.Blocks;

import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

/** Interrupt a single inventory target after the first pickup. Same Agent program must finish it. */
final class MiningReturnGameTest {
    private static TestServerContext world;
    private static boolean spawned;

    private static Item drop;

    static void run(ClientGameTestContext context, TestServerContext server, boolean stone) {
        server.runCommand("difficulty normal");
        server.runCommand("time set midnight");
        server.runCommand("gamerule spawn_mobs false");
        server.runCommand("clear @p");
        server.runCommand("give @p iron_pickaxe");
        server.runCommand("give @p iron_sword");
        // A thin floor of the requested material above air, or a separate ore pocket on unmineable ground.
        drop = stone ? Items.COBBLESTONE : Items.COAL;
        if (!stone) server.runCommand("fill -6 118 -6 14 119 12 bedrock");
        server.runCommand("fill 5 120 3 9 121 5 " + (stone ? "stone" : "coal_ore"));
        context.waitTicks(12);
        world = server;
        spawned = false;
        context.runOnClient(c -> traceGoals());
        String params = stone ? "{\"item\":\"cobblestone\"}" : "{\"item\":\"coal\"}";
        try {
            var result = ConfinedWorkClientGameTest.runProcess(context, "session:miningReturn", params, 1800, null);
            int count = context.computeOnClient(c -> c.player.getInventory().countItem(drop));
            System.out.println("MINEBOT_VERIFY miningReturn count=" + count + " spawned=" + spawned + " " + result);
            check(spawned && count >= 8 && result.get("resumed").getAsBoolean()
                && result.get("errors").getAsInt() == 0, "mining return " + result);
        } finally {
            world = null;
        }
    }

    /** Use a regular generated world. No fill or setblock, so both the cave and its approaches are original. */
    static void natural(ClientGameTestContext context) {
        String seed = "3330751558529218115";
        try (var level = context.worldBuilder().setUseConsistentSettings(false).adjustSettings(settings -> {
            settings.setName("MineBotMiningCave");
            settings.setSeed(seed);
            settings.setGenerateStructures(true);
        }).create()) {
            var server = level.getServer();
            server.runCommand("difficulty peaceful");
            server.runCommand("gamemode survival @p");
            // A two-layer natural ceiling above cave air, located by surveying the seed once.
            BlockPos start = new BlockPos(-59, 4, 3);
            server.runCommand("forceload add -64 0 -49 15");
            level.getClientLevel().waitForChunksDownload();
            for (int tick = 0; !server.computeOnServer(s -> s.overworld().isLoaded(start)); tick++) {
                check(tick < 600, "cave chunk did not load");
                context.waitTick();
            }
            check(server.computeOnServer(s -> {
                var over = s.overworld();
                return over.getBlockState(start).isAir() && over.getBlockState(start.above()).isAir()
                    && over.getBlockState(start.below()).is(Blocks.STONE)
                    && over.getBlockState(start.below(2)).is(Blocks.STONE) && over.getBlockState(start.below(3)).isAir();
            }), "the seed no longer has the expected cave roof");
            server.runCommand("clear @p");
            server.runCommand("give @p iron_pickaxe");
            server.runCommand("give @p iron_sword");
            server.runCommand("give @p cobblestone");
            server.runCommand("tp @p " + (start.getX() + .5) + " " + start.getY() + " " + (start.getZ() + .5));
            context.waitFor(c -> c.player.blockPosition().equals(start) && c.player.onGround(), 400);
            context.waitTicks(20);
            world = server;
            context.runOnClient(c -> {
                BaritoneAPI.getSettings().allowInventory.value = true;
                traceGoals();
            });
            try (BodyIpc body = BodyIpc.connect(context)) {
                String id = body.startObjective("mine:7:stone,cobblestone:cobblestone", 800);
                var terminal = body.awaitCommand(id, 800);
                int count = context.computeOnClient(c -> c.player.getInventory().countItem(Items.COBBLESTONE));
                System.out.println("MINEBOT_VERIFY natural seed=" + seed + " start=" + start
                    + " count=" + count + " status=" + terminal.get("status") + " events=" + terminal.get("path_events")
                    + " end=" + terminal.get("position"));
                check(count >= 8 && "completed".equals(terminal.get("status").getAsString()), "cave mining incomplete");
            } finally {
                world = null;
            }
        }
    }

    /** Isolate the same post-pickup request over a drop, a finite cave, and solid ground. */
    static void supports(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        world = server;
        boolean collected = true;
        try {
            context.runOnClient(c -> traceGoals());
            for (String floor : java.util.List.of("open", "cave", "solid", "vault")) {
                // Identical inventory and one removed cell. Only change material underneath the deposit.
                server.runCommand("kill @e[type=item]");
                server.runCommand("clear @p");
                server.runCommand("give @p iron_pickaxe");
                server.runCommand("give @p iron_sword");
                server.runCommand("give @p cobblestone");
                server.runCommand("fill -6 118 -6 14 119 12 stone");
                server.runCommand("fill 5 120 3 9 121 5 stone");
                if (floor.equals("vault")) {
                    // The cave wall is outside the chunk scanned for this group of goals.
                    server.runCommand("fill -29 107 -29 29 117 -1 andesite");
                    server.runCommand("fill -29 107 0 29 117 29 andesite");
                    server.runCommand("fill -28 108 -28 28 117 28 air");
                    server.runCommand("fill -28 118 -28 28 119 28 stone");
                } else if (!floor.equals("open")) {
                    server.runCommand("fill -7 107 -7 15 117 13 andesite");
                    if (floor.equals("cave")) server.runCommand("fill -6 108 -6 14 117 12 air");
                }
                server.runCommand("setblock 6 119 0 air");
                server.runCommand("tp @p 6.43 119 0.557");
                context.waitTicks(12);
                System.out.println("MINE_SUPPORT_BEGIN " + floor);
                String id = body.startObjective("mine:7:stone,cobblestone:cobblestone", 400);
                var terminal = body.awaitCommand(id, 400);
                int count = context.computeOnClient(c -> c.player.getInventory().countItem(Items.COBBLESTONE));
                System.out.println("MINE_SUPPORT " + floor + " count=" + count + " status=" + terminal.get("status")
                    + " events=" + terminal.get("path_events") + " edits=" + terminal.get("world_edit_count"));
                collected &= count >= 8 && "completed".equals(terminal.get("status").getAsString());
            }
        } finally {
            world = null;
        }
        check(collected, "one or more support geometries left the inventory request incomplete");
    }

    /** Keep the exact goal set in the test log. The last crosshair hit can be unrelated to a failed path. */
    private static void traceGoals() {
        var baritone = BaritoneAPI.getProvider().getPrimaryBaritone();
        var settings = BaritoneAPI.getSettings();
        System.out.println("MINE_SETTINGS max=" + settings.mineMaxOreLocationsCount.value
            + " internal=" + settings.forceInternalMining.value + " air=" + settings.internalMiningAirException.value);
        baritone.getGameEventHandler().registerEventListener(new AbstractGameEventListener() {
            @Override
            public void onPathEvent(PathEvent event) {
                if (world == null || !baritone.getMineProcess().isActive()
                    || !(event == PathEvent.CALC_STARTED || event == PathEvent.CALC_FAILED
                        || event == PathEvent.CALC_FINISHED_NOW_EXECUTING)) return;
                var pathing = baritone.getPathingBehavior();
                if (!(pathing.getGoal() instanceof GoalComposite group)) return;
                var ctx = baritone.getPlayerContext();
                var cells = new java.util.LinkedHashSet<BlockPos>();
                for (var goal : group.goals()) {
                    if (!(goal instanceof IGoalRenderPos at)) continue;
                    var feet = at.getGoalPos();
                    while (goal.isInGoal(feet)) {
                        cells.add(feet);
                        feet = feet.below();
                    }
                }
                var log = new StringBuilder();
                int supported = 0;
                for (BlockPos feet : cells) {
                    var floor = feet.below();
                    if (MovementHelper.canWalkOn(ctx, floor)) supported++;
                    log.append(' ').append(feet.getX()).append(',').append(feet.getY()).append(',').append(feet.getZ())
                        .append('/').append(BuiltInRegistries.BLOCK.getKey(ctx.world().getBlockState(floor).getBlock()).getPath());
                }
                System.out.println("MINE_GOALS " + event + " player=" + ctx.playerFeet().toShortString()
                    + " goals=" + group.goals().length + " cells=" + cells.size() + " supported=" + supported + log);
            }
        });
    }

    static void tick(ClientGameTestContext context) {
        if (spawned || !context.computeOnClient(c -> c.player.getInventory().countItem(drop) > 0)) return;
        spawned = true;
        world.runCommand("execute at @p run summon husk ~ ~ ~1.5 {Health:6f,PersistenceRequired:1b}");
    }
}
