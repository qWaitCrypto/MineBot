package dev.minebot.client.body.gametest;

import baritone.api.BaritoneAPI;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.minebot.client.body.SpawnMessage;
import net.fabricmc.fabric.api.client.gametest.v1.FabricClientGameTest;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestSingleplayerContext;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.item.ItemStack;

/**
 * Body actions driven over the client's own IPC in a singleplayer world,
 * with no server, no Python and no model: the regression suite for what
 * failed live. Each case builds its arena with commands, so it proves one
 * Body link, never a capability (from-zero runs do that).
 *
 * Run: ./gradlew :client:body:runClientGameTest
 */
public class BodyClientGameTest implements FabricClientGameTest {
    static volatile boolean ignite;
    private static final int X = 0, Y = 120, Z = 0; // the floor's top face is at Y

    @Override
    public void runTest(ClientGameTestContext context) {
        // A confined-work case belongs to its own class: do not start this world.
        String picked = System.getenv().getOrDefault("MINEBOT_GAMETEST_CASE", "");
        if (picked.startsWith("confinedWork") || picked.startsWith("notch")) return;
        if (picked.equals("miningNatural")) {
            MiningReturnGameTest.natural(context);
            return;
        }
        if (picked.equals("plantSeedWalk")) {
            plantSeedWalk(context);
            return;
        }
        try (TestSingleplayerContext world = context.worldBuilder().create()) {
            TestServerContext server = world.getServer();
            server.runCommand("difficulty peaceful");
            server.runCommand("time set day");
            server.runCommand("gamemode survival @p");
            server.runCommand("forceload add " + (X - 16) + " " + (Z - 16) + " " + (X + 32) + " " + (Z + 32));
            world.getClientLevel().waitForChunksDownload();
            // The floor first: teleported above an unbuilt arena, the player fell to its death.
            arena(server);
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
            context.waitFor(client -> client.player.onGround() && client.player.getY() >= Y - 0.01, 400);
            // As in the live client's baritone/settings.txt: Baritone keeps the
            // best pickaxe in hotbar slot 0 and a throwaway block in slot 8.
            context.runOnClient(client -> BaritoneAPI.getSettings().allowInventory.value = true);
            if (picked.equals("handWalk")) { HandWalkGameTest.run(context, server); return; }
            if (picked.equals("spikeFall")) {
                dev.minebot.client.body.SpikeFallGameTest.run(context, server);
                return;
            }
            if (picked.equals("bankEntry")) {
                dev.minebot.client.body.BankEntryGameTest.run(context, server);
                // The close stand to the east is behind a low flooded lip.
                // A single composite walk should choose the open west corridor.
                server.runCommand("fill -7 139 3 6 143 5 minecraft:bedrock");
                server.runCommand("fill -6 140 4 5 141 4 minecraft:air");
                server.runCommand("setblock 0 140 4 minecraft:oak_sign");
                server.runCommand("setblock 1 141 4 minecraft:bedrock");
                server.runCommand("fill 1 140 4 3 140 4 minecraft:water");
                server.runCommand("tp @p 0.5 140 4.5");
                context.waitFor(c -> c.player.onGround() && !c.player.isInWater()
                    && c.player.blockPosition().equals(new BlockPos(0, 140, 4)), 200);
                try (BodyIpc body = BodyIpc.connect(context)) {
                    String id = body.startWaterWalk("any:near:4:140:4:0|near:-5:140:4:0", 240, true);
                    JsonObject end = body.terminal(id, 280, () -> {});
                    check("completed".equals(end.get("status").getAsString()) && context.computeOnClient(
                        c -> c.player.blockPosition().equals(new BlockPos(-5, 140, 4))),
                        "failed to use the accessible stand " + end);
                    System.out.println("MINEBOT_SWIM PASS alternativeStand");
                }
                return;
            }
            if (picked.equals("fireHandoff")) {
                fireHandoff(context, server);
                return;
            }
            if (picked.equals("stockpile") || picked.equals("stockpilePlain")) {
                stockpile(context, server, picked.equals("stockpile"));
                return;
            }
            if (picked.equals("pourCells")) {
                CellGameTests.pour(context, server);
                return;
            }
            if (picked.equals("cellProgram")) {
                CellGameTests.cast(context, server);
                return;
            }
            if (picked.equals("ownWall")) {
                CellGameTests.wall(context, server, false);
                return;
            }
            if (picked.equals("sealedWall")) {
                CellGameTests.wall(context, server, true);
                return;
            }
            if (picked.equals("miningReturn") || picked.equals("miningReturnStone")) {
                MiningReturnGameTest.run(context, server, picked.equals("miningReturnStone"));
                return;
            }
            if (picked.equals("spanWalk")) {
                CellGameTests.spanWalk(context, server);
                return;
            }
            if (picked.equals("standingOrder")) {
                server.runCommand("clear @p");
                server.runCommand("item replace entity @p weapon.offhand with shield");
                server.runCommand("summon cow 14.5 120 4.5 {NoAI:1b,Invulnerable:1b,PersistenceRequired:1b}");
                StandingOrderGameTest.run(context, server);
                return;
            }
            if (picked.equals("burningFight") || picked.equals("burningFightLow")) {
                server.runCommand("difficulty normal");
                server.runCommand("time set day");
                server.runCommand("clear @p");
                server.runCommand("fill -6 119 -6 14 123 12 obsidian hollow");
                if (picked.endsWith("Low")) server.runOnServer(s -> {
                    var player = s.getPlayerList().getPlayers().getFirst();
                    player.setHealth(9);
                    player.getFoodData().setFoodLevel(16);
                    player.getFoodData().setSaturation(0);
                });
                server.runCommand("tp @p 3.5 120 4.5");
                for (var piece : new String[][] {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
                        {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}, {"weapon.mainhand", "iron_sword"}})
                    server.runCommand("item replace entity @p " + piece[0] + " with " + piece[1]);
                server.runCommand("give @p shield");
                server.runCommand("give @p cooked_beef 12");
                server.runCommand("give @p water_bucket");
                for (int z : new int[] {3, 5, 7})
                    server.runCommand("summon silverfish 9.5 120 " + z + ".5 {PersistenceRequired:1b}");
                ignite = false;
                JsonObject result = ConfinedWorkClientGameTest.runProcess(
                    context, "session:burningFight", "{}", 1400, null);
                int kills = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getStats()
                    .getValue(net.minecraft.stats.Stats.ENTITY_KILLED.get(net.minecraft.world.entity.EntityType.SILVERFISH)));
                int deaths = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getStats()
                    .getValue(net.minecraft.stats.Stats.CUSTOM.get(net.minecraft.stats.Stats.DEATHS)));
                result.addProperty("kills", kills);
                result.addProperty("deaths", deaths);
                System.out.println("MINEBOT_FIRE " + picked + " " + result);
                check(result.get("burned").getAsBoolean() && result.get("out").getAsBoolean()
                    && deaths == 0 && kills == 3, "burning during an encounter " + result);
                return;
            }
            if (picked.equals("splitFight")) {
                SplitFightGameTest.run(context, server);
                return;
            }
            if (picked.equals("agentAbsent") || picked.equals("bodyReadTimeout")) {
                server.runCommand("gamerule advance_time false");
                server.runCommand("clear @p");
                server.runCommand("give @p diamond_pickaxe");
                server.runCommand("setblock 5 120 4 iron_ore");
                server.runCommand("setblock 7 120 4 gold_ore");
                server.runCommand("setblock 9 120 4 diamond_ore");
                JsonObject result = ConfinedWorkClientGameTest.runProcess(
                    context, "session:" + picked, "{}", 2400, null);
                check(result.get("passed").getAsBoolean(), picked + " " + result);
                System.out.println("MINEBOT_FAULT PASS " + picked + " " + result);
                return;
            }
            try (BodyIpc body = BodyIpc.connect(context)) {
                String only = System.getenv().getOrDefault("MINEBOT_GAMETEST_CASE", "");
                if (only.equals("terrainCeiling")) {
                    terrainCeiling(context, server, body);
                    return;
                }
                if (only.equals("guardWhileMoving")) {
                    String walk = body.startNear(12, Y, 4, 1, 400);
                    JsonObject setting = new JsonObject();
                    setting.addProperty("guard_shots", true);
                    JsonObject receipt = body.command("setInstincts", setting, 100);
                    check("instincts_set".equals(receipt.get("reason").getAsString())
                        && receipt.get("guard_shots").getAsBoolean()
                        && walk.equals(receipt.get("active_action_id").getAsString()), "guard during walk " + receipt);
                    JsonObject end = body.awaitCommand(walk, 400);
                    check("completed".equals(end.get("status").getAsString())
                        && end.get("guard_shots").getAsBoolean(), "walk after guard " + end);
                    guardShots(body, false);
                    check(!body.state().get("guard_shots").getAsBoolean(), "guard not released");
                    System.out.println("MINEBOT_TERRAIN guardWhileMoving walk preserved, guard on then off");
                    return;
                }
                if (only.equals("pourActions")) {
                    pourDestination(context, server, body);
                    pourAtFeet(context, server, body);
                    System.out.println("MINEBOT_POUR PASS pourAtFeet");
                    return;
                }
                if (only.equals("swimBanks")) {
                    WaterNavigationGameTests.fromBank(context, server, body);
                    WaterNavigationGameTests.goals(context, server, body, "swimHighRim");
                    return;
                }
                if (only.equals("swimPockets")) {
                    swimToAirPocket(context, server, body, false);
                    swimToAirPocket(context, server, body, true);
                    return;
                }
                if (only.equals("miningSupport")) {
                    MiningReturnGameTest.supports(context, server, body);
                    return;
                }
                if (only.equals("approachLedge")) {
                    // Check that arrival after a two-step descent also stops
                    // the player from sliding off the lip.
                    server.runCommand("fill 3 120 2 14 124 6 air");
                    server.runCommand("fill 3 119 2 7 119 6 stone");
                    server.runCommand("fill 8 107 2 14 119 6 air");
                    server.runCommand("fill 8 118 2 8 118 6 stone");
                    server.runCommand("fill 9 117 2 9 117 6 stone");
                    server.runCommand("setblock 10 117 5 stone");
                    context.waitTicks(10);
                    String stands = "any:near:9:118:4:0|near:10:118:5:0";
                    for (String goal : new String[]{stands, "walk:" + stands, "near:9:118:4:0"}) {
                        server.runCommand("tp @p 3.5 120 4.5 -90 0");
                        context.waitTicks(10);
                        JsonObject stop = body.awaitCommand(body.startObjective(goal, 220), 260);
                        context.waitTicks(20);
                        BlockPos after = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().blockPosition());
                        System.out.println("approachLedge goal=" + goal + " reason=" + stop.get("reason")
                            + " position=" + stop.get("position") + " motion=" + stop.get("stop_motion") + " after=" + after);
                        check("completed".equals(stop.get("status").getAsString())
                            && stop.has("stop_motion") && stop.getAsJsonObject("stop_motion").get("settled").getAsBoolean()
                            && (after.equals(new BlockPos(9,118,4)) || (goal.contains("|") && after.equals(new BlockPos(10,118,5)))),
                            "approachLedge slipped past the stand for " + goal + ": " + after);
                    }
                    System.out.println("MINEBOT_FREEBODY PASS approachLedge held both kinds of stand");
                    return;
                }
                if (only.equals("scanAndStop")) {
                    server.runCommand("setblock 10 99 4 minecraft:emerald_block");
                    context.waitFor(client -> client.level.getBlockState(new BlockPos(10,99,4))
                        .is(net.minecraft.world.level.block.Blocks.EMERALD_BLOCK), 100);
                    JsonObject scan = new JsonObject();
                    JsonArray types = new JsonArray();
                    types.add("emerald_block");
                    scan.add("block_types", types);
                    scan.addProperty("radius", 12);
                    for (int height : new int[] {16, 24}) {
                        scan.addProperty("y_radius", height);
                        JsonObject data = body.worldRead("findBlocks", scan).getAsJsonObject("data");
                        JsonObject box = data.getAsJsonObject("coverage");
                        check(box.get("complete").getAsBoolean() && box.get("cells_read").getAsInt() == 625*(2*height+1)
                            && box.getAsJsonArray("min").get(1).getAsInt() == Y-height
                            && data.get("totalMatches").getAsInt() == (height == 16 ? 0 : 1), "scan: " + data);
                        System.out.println("scanAndStop coverage " + box + " matches=" + data.get("totalMatches"));
                    }
                    server.runCommand("fill 3 120 2 11 124 6 air");
                    server.runCommand("fill 3 119 2 8 119 6 stone");
                    server.runCommand("fill 9 119 2 13 119 6 air");
                    server.runCommand("fill 9 118 2 9 118 6 stone");
                    server.runCommand("fill 10 107 2 13 118 6 air");
                    context.waitTicks(10);
                    JsonObject stop = body.awaitCommand(body.startObjective("goto:9:119:4", 220), 260);
                    context.waitTicks(20);
                    check(stop.has("stop_motion") && stop.getAsJsonObject("stop_motion").get("settled").getAsBoolean()
                        && context.computeOnClient(client -> client.player.onGround() && client.player.blockPosition().equals(new BlockPos(9,119,4))),
                        "downhill stop: " + stop);
                    System.out.println("scanAndStop landed " + stop.get("stop_motion"));
                    return;
                }
                if (only.equals("closeMeleeExposure")) {
                    closeMeleeExposure(context, server, body);
                    return;
                }
                if (only.startsWith("flee")) {
                    FleeGameTests.run(context, server, body, only);
                    return;
                }
                if (only.equals("mealOnStair")) {
                    mealOnStair(context, server, body);
                    return;
                }
                if (only.equals("drawAcrossHazards")) {
                    drawAcrossHazards(context, server, body);
                    return;
                }
                if (only.equals("contactCancelDraw")) {
                    contactCancelDraw(context, server, body);
                    return;
                }
                if (only.equals("contactFocus")) {
                    contactFocus(context, server, body);
                    return;
                }
                if (only.equals("contactSword")) {
                    contactSword(context, server, body);
                    return;
                }
                if (only.equals("contactDetour") || only.equals("contactHigh")) {
                    contactDetour(context, server, body, only.equals("contactHigh"));
                    return;
                }
                if (only.equals("contactOutside") || only.equals("contactExternal")) {
                    contactOutside(context, server, body, only.equals("contactExternal"));
                    return;
                }
                if (only.equals("contactAdvance") || only.equals("contactGap")) {
                    contactAdvance(context, server, body, only.equals("contactGap"));
                    return;
                }
                if (only.startsWith("avert")) {
                    AvertGameTests.run(context, server, body, only);
                    return;
                }
                if (only.equals("walkAroundGroundFire")) {
                    walkAroundGroundFire(context, server, body);
                    return;
                }
                if (only.equals("sidePlaceAscend")) {
                    sidePlaceAscend(context, server, body);
                    return;
                }
                if (only.isEmpty() || only.equals("spatialSense")) spatialSense(context, server, body);
                if (only.equals("spatialSense")) return;
                if (only.equals("lightTheWalk")) {
                    lightTheWalk(context, server, body);
                    return;
                }
                if (only.equals("escapeCave") || only.equals("escapeNight") || only.equals("escapeWater") || only.equals("escapeCobweb")
                    || only.equals("escapeSlope") || only.equals("escapeDescent")) {
                    escapeArena(context, server, body, only);
                    return;
                }
                if (only.equals("fightWall")) {
                    FightWallGameTest.run(context, server, body);
                    return;
                }
                if (only.equals("inventoryCursorRecovery")) {
                    InventoryCursorGameTest.run(context, server, body);
                    return;
                }
                if (only.equals("flyingMeleeDeepWater")) {
                    FlyingMeleeWaterGameTest.run(context, server, body);
                    return;
                }
                if (only.equals("crossWorld")) {
                    PassageGameTests.portals(context, server, body, false);
                    return;
                }
                if (only.equals("crossDrop")) {
                    PassageGameTests.portals(context, server, body, true);
                    return;
                }
                if (only.equals("deepOpening")) {
                    PassageGameTests.opening(context, server, body);
                    return;
                }
                if (only.equals("waterAcceptance")) {
                    WaterNavigationGameTests.acceptance(context, server, body);
                    burningBodyStepsIntoFlowingWater(context, server, body);
                    System.out.println("MINEBOT_WATER PASS burningWaterEscape extinguished=true");
                    return;
                }
                if (only.equals("waterNavigation")) {
                    WaterNavigationGameTests.run(context, server, body);
                    return;
                }
                if (only.equals("swimScopeRecovery")) {
                    WaterNavigationGameTests.scopeRecovery(context, server, body);
                    return;
                }
                if (only.startsWith("explore")) {
                    ExploreGameTests.run(context, server, body, only);
                    return;
                }
                if (only.equals("swimSurfaceAndHold") || only.equals("swimDive") || only.equals("swimCrossing")
                    || only.equals("diveOpenWater")
                    || only.equals("diveChannel") || only.equals("lavaCave")
                    || only.equals("riverPlus40") || only.equals("twoRivers") || only.equals("leavesOverWater") || only.equals("sealedDive")
                    || only.equals("swimDeepPool") || only.equals("swimPursuit") || only.equals("swimFlight")
                    || only.equals("swimExposure") || only.equals("swimNoBank")
                    || only.equals("swimFarBank") || only.equals("swimHighRim") || only.equals("pillarAfloat")) {
                    WaterNavigationGameTests.goals(context, server, body, only);
                    return;
                }
                if (only.equals("shelterSealsOffCentre") || only.equals("mainline20")) shelterSealsOffCentre(context, server, body);
                if (only.equals("digDownInTheDarkWithTorches") || only.equals("mainline20")) digDownInTheDarkWithTorches(context, server, body);
                if (only.equals("fishCatchesAFish") || only.equals("mainline20")) fishCatchesAFish(context, server, body);
                if (only.equals("liquidsAreSeen") || only.equals("mainline20")) liquidsAreSeen(context, server, body);
                if (only.equals("swimToAirPocket") || only.equals("mainline20")) swimToAirPocket(context, server, body, false);
                if (only.equals("swimOntoLedge") || only.equals("mainline20")) swimToAirPocket(context, server, body, true);
                if (only.equals("shelterSealsOffCentre") || only.equals("digDownInTheDarkWithTorches")
                    || only.equals("fishCatchesAFish") || only.equals("liquidsAreSeen") || only.equals("swimToAirPocket") || only.equals("swimOntoLedge")
                    || only.equals("mainline20")) return;
                if (only.equals("digDownStopsAboveCave")) {
                    digDownStopsAboveCave(context, server, body);
                    return;
                }
                if (only.equals("digDownMaxStepsInRock")) {
                    digDownMaxStepsInRock(context, server, body);
                    return;
                }
                if (only.equals("walkLimits")) {
                    walkLimits(context, server, body);
                    return;
                }
                if (only.equals("guardedMelee")) {
                    guardedMelee(context, server, body);
                    return;
                }
                if (only.equals("stationaryFight")) {
                    stationaryFight(context, server, body);
                    return;
                }
                if (only.equals("approachDigAllowance")) {
                    approachDigAllowance(context, server, body);
                    return;
                }
                if (only.equals("portalFrameAtomic")) {
                    portalFrameAtomic(context, server, body);
                    return;
                }
                if (only.equals("plantStartWalk")) {
                    plantStartWalk(context, server, body);
                    return;
                }
                if (only.equals("walkCirclingStops")) {
                    walkCirclingStops(context, server, body);
                    return;
                }
                if (only.equals("smeltInTheBackground")) {
                    smeltInTheBackground(context, server, body);
                    return;
                }
                if (only.equals("dragonRisesBodyLeaves")) {
                    dragonRisesBodyLeaves(context, server, body);
                    return;
                }
                if (only.equals("dragonHeadMelee")) {
                    dragonHeadMelee(context, server, body);
                    return;
                }
                if (only.equals("dragonShootsOnlySwooping")) {
                    dragonShootsOnlySwooping(context, server, body);
                    return;
                }
                if (only.equals("endermanAngryElsewhere")) {
                    endermanAngryElsewhere(context, server, body);
                    return;
                }
                if (only.equals("cloudAroundOverNearest")) {
                    cloudAroundOverNearest(context, server, body);
                    return;
                }
                if (only.equals("stepIntoAnotherCloud")) {
                    stepIntoAnotherCloud(context, server, body);
                    return;
                }
                if (only.equals("dragonBreathMelee")) {
                    dragonBreathMelee(context, server, body);
                    return;
                }
                if (only.equals("dragonPerchFromAfar")) {
                    dragonPerchFromAfar(context, server, body);
                    return;
                }
                if (only.equals("dragonWaitsForPerch")) {
                    dragonWaitsForPerch(context, server, body);
                    return;
                }
                if (only.equals("eyesOffEnderman")) {
                    eyesOffEnderman(context, server, body);
                    return;
                }
                if (only.equals("watchAndKillEnderman")) {
                    watchAndKillEnderman(context, server, body);
                    return;
                }
                if (only.equals("stareGuard")) {
                    stareGuard(context, server, body);
                    return;
                }
                if (only.equals("dragonHeadArrow")) {
                    dragonHeadArrow(context, server, body);
                    return;
                }
                if (only.equals("clearShotSpot")) {
                    clearShotSpot(context, server, body);
                    return;
                }
                if (only.equals("farCrystalListed")) {
                    farCrystalListed(context, server, body);
                    return;
                }
                if (only.equals("dragonFacts")) {
                    dragonFacts(context, server, body);
                    return;
                }
                if (only.equals("pathAroundCloud")) {
                    pathAroundCloud(context, server, body);
                    return;
                }
                if (only.equals("walkLookDown")) {
                    walkLookDown(context, server, body);
                    return;
                }
                if (only.equals("stepToLookDown")) {
                    stepToLookDown(context, server, body);
                    return;
                }
                if (only.equals("stepBesideFire")) {
                    stepBesideFire(context, server, body);
                    return;
                }
                if (only.equals("horizontalWaypoints")) {
                    horizontalWaypoints(context, server, body);
                    return;
                }
                if (only.equals("stepGroundChanged")) {
                    stepGroundChanged(context, server, body);
                    return;
                }
                if (only.equals("keepMovingStaysSafe")) {
                    keepMovingStaysSafe(context, server, body);
                    return;
                }
                if (only.equals("keepMovingFromOutsideArea")) {
                    keepMovingFromOutsideArea(context, server, body);
                    return;
                }
                if (only.equals("keepMovingFromArrivalPlatform")) {
                    keepMovingFromArrivalPlatform(context, server, body);
                    return;
                }
                if (only.equals("legsKeepGoingThroughHands")) {
                    legsKeepGoingThroughHands(context, server, body);
                    return;
                }
                if (only.equals("legsResumeAfterLegAction")) {
                    legsResumeAfterLegAction(context, server, body);
                    return;
                }
                if (only.equals("legsEndWhenWalledIn")) {
                    legsEndWhenWalledIn(context, server, body);
                    return;
                }
                if (only.equals("legsStandReplacesPausedLegs")) {
                    legsStandReplacesPausedLegs(context, server, body);
                    return;
                }
                if (only.equals("gazeHoldsStanding")) {
                    gazeHoldsStanding(context, server, body);
                    return;
                }
                if (only.equals("legsResetOnDeath")) {
                    legsResetOnDeath(context, server, body);
                    return;
                }
                if (only.equals("legsAll")) {
                    legsKeepGoingThroughHands(context, server, body);
                    legsResumeAfterLegAction(context, server, body);
                    legsStandReplacesPausedLegs(context, server, body);
                    legsEndWhenWalledIn(context, server, body);
                    gazeHoldsStanding(context, server, body);
                    legsResetOnDeath(context, server, body);
                    return;
                }
                if (only.equals("handsWhileLegsMove")) {
                    handsWhileLegsMove(context, server, body);
                    return;
                }
                if (only.equals("keepMovingLookDown")) {
                    keepMovingLookDown(context, server, body);
                    return;
                }
                if (only.equals("walkThroughRing")) {
                    walkThroughRing(context, server, body);
                    return;
                }
                if (only.equals("walkIntoEndPortal")) {
                    walkIntoEndPortal(context, server, body);
                    return;
                }
                if (only.equals("endBedExplodesNearDragon") || only.equals("endOptions")) {
                    endBedExplodesNearDragon(context, server, body, only.equals("endOptions"));
                    return;
                }
                if (only.equals("groundAroundShaft")) {
                    groundAroundShaft(context, server, body);
                    return;
                }
                if (only.equals("pillarOverDrop")) {
                    pillarOverDrop(context, server, body);
                    return;
                }
                if (only.startsWith("fightUnit")) {
                    fightUnitCases(context, server, body, only);
                    return;
                }
                if (only.startsWith("freeBody")) {
                    freeBodyCases(context, server, body, only);
                    return;
                }
                if (only.startsWith("surfaceWater")) {
                    surfaceWaterCases(context, server, body, only);
                    return;
                }
                if (only.startsWith("exposure")) {
                    exposureCases(context, server, body, only);
                    return;
                }
                if (only.startsWith("instinct")) {
                    instinctCases(context, server, body, only);
                    return;
                }
                if (only.startsWith("suffocate")) {
                    suffocateCases(context, server, body, only);
                    return;
                }
                if (only.isEmpty() || only.equals("threatFacts")) threatFacts(context, server, body);
                if (only.equals("threatFacts")) return;
                if (only.isEmpty() || only.startsWith("shelter")) shelterCases(context, server, body, only);
                if (only.isEmpty() || only.equals("pillarUpRaisesThreeBlocks")) {
                    pillarUpRaisesThreeBlocks(context, server, body);
                }
                if (only.isEmpty() || only.equals("raiseShieldBlocksSkeletonArrows")) {
                    raiseShieldBlocksSkeletonArrows(context, server, body);
                }
                if (only.isEmpty() || only.equals("rangedAttackRemovesEndCrystal")) {
                    rangedAttackRemovesEndCrystal(context, server, body);
                }
                if (only.isEmpty() || only.equals("bowHitsPillarCrystals")) bowHitsPillarCrystals(context, server, body);
                if (only.isEmpty() || only.equals("leadHitsMovingTarget")) leadHitsMovingTarget(context, server, body);
                if (only.isEmpty() || only.equals("rangedEndsAtRelease")) rangedEndsAtRelease(context, server, body);
                if (only.isEmpty() || only.equals("rangedOutOfRangeHonest")) rangedOutOfRangeHonest(context, server, body);
                if (only.isEmpty() || only.equals("pillarFromOffCentre")) pillarFromOffCentre(context, server, body);
                if (only.isEmpty() || only.equals("pillarShovedMidColumn")) pillarShovedMidColumn(context, server, body);
                if (only.isEmpty() || only.equals("pillarPushedAside")) pillarPushedAside(context, server, body);
                if (only.equals("pillarFromTable")) pillarFromTable(context, server, body);
                if (only.isEmpty() || only.equals("pillarToCagedCrystal")) {
                    pillarToCagedCrystal(context, server, body);
                }
                if (only.isEmpty() || only.equals("collectRoutesToStandingCell")) {
                    collectRoutesToStandingCell(context, server, body);
                }
                if (only.isEmpty() || only.equals("collectOreRegression") || only.equals("collectOreInReach")) {
                    collectOreInReach(context, server, body);
                }
                if (only.isEmpty() || only.equals("collectOreRegression") || only.equals("collectOreInCeiling")) {
                    collectOreInCeiling(context, server, body);
                }
                if (only.isEmpty() || only.equals("meleePerchedDragon")) {
                    meleePerchedDragon(context, server, body);
                }
                if (only.isEmpty() || only.equals("farDragonAndFall")) farDragonAndFall(context, server, body);
                if (only.isEmpty() || only.equals("cushionFall")) cushionFall(context, server, body);
                if (only.isEmpty() || only.equals("fallIntoLava")) fallIntoLava(context, server, body);
                if (only.isEmpty() || only.equals("hurtHere")) hurtHere(context, server, body);
                if (only.isEmpty() || only.equals("discardItemTowardPiglin")) {
                    discardItemTowardPiglin(context, server, body);
                }
                if (only.isEmpty() || only.equals("discardItemUnknownTargetDropsNothing")) {
                    discardItemUnknownTargetDropsNothing(context, server, body);
                }
                if (only.isEmpty() || only.equals("raiseShieldWithoutShieldReportsNoShield")) {
                    raiseShieldWithoutShieldReportsNoShield(context, server, body);
                }
                if (only.isEmpty() || only.equals("noRouteSaysWhy")) noRouteSaysWhy(context, server, body);
                if (only.isEmpty() || only.equals("engageSight")) engageSight(context, server, body);
                if (only.equals("engageDrawsTheBestWeapon")) engageDrawsTheBestWeapon(context, server, body);
                if (only.equals("engageTrade")) engageTrade(context, server, body);
                if (only.isEmpty() || only.equals("endArrivalTunnel")) endArrivalTunnel(context, server, body);
                if (only.isEmpty() || only.equals("makeWayOutOfFloodedPocket")) makeWayOutOfFloodedPocket(context, server, body);
                if (only.isEmpty() || only.equals("ascendMakesWayFromFloodedPit")) ascendMakesWayFromFloodedPit(context, server, body);
                if (only.isEmpty() || only.startsWith("carriedBed")) carriedBedCases(context, server, body, only);
                if (only.isEmpty() || only.equals("spawnMessages")) spawnMessagesReachTheState(context, server, body);
                if (only.isEmpty() || only.equals("useReceipt")) bedRefusalReachesTheState(context, server, body);
                if (only.isEmpty() || only.equals("chest")) chestTransfersReachBothHalves(context, server, body);
                if (only.equals("lava")) {
                    leavesLavaWhenTheNamedExitTurnedToLava(context, server, body);
                    leavesLavaOntoTheReportedExit(context, server, body);
                }
                if (only.equals("settledLavaChannel")) settledLavaChannel(context, server, body);
                if (only.equals("lavaForecast")) lavaFlowTowardANetherStandIsReported(context, server, body);
                if (only.equals("lavaTowardTheHole")) lavaRunsTowardTheHoleNotTheBody(context, server, body);
                if (only.equals("drowningExposure")) drowningCountsBeforeTheAirIsGone(context, server, body);
                if (only.equals("useMeetsItsBlock")) useMeetsTheBlockItIsFor(context, server, body);
                if (only.equals("burningWaterEscape")) burningBodyStepsIntoFlowingWater(context, server, body);
                if (only.equals("pourAtFeet")) pourAtFeet(context, server, body);
                if (only.equals("pourDestination")) pourDestination(context, server, body);
                if (only.equals("harmfulCloudFacts")) harmfulCloudFacts(context, server, body);
                if (only.isEmpty() || only.equals("stepsAndStepTo")) stepsAndStepTo(context, server, body);
                if (only.equals("exposedOreFacts")) exposedOreFacts(context, server, body);
                if (only.equals("waterSource")) {
                    bucketFillsFromSource(context, server, body);
                    seagrassIsNoWaterSourceInReach(context, server, body);
                }
                if (only.equals("liquidCellsAreNamed")) liquidCellsAreNamed(context, server, body);
                if (only.equals("buildMissingMaterial") || only.equals("clearWithoutRoute"))
                    blockedCuboid(context, server, body, only.equals("buildMissingMaterial"));
                if (only.equals("clearStatic")) clearStatic(context, server, body);
                if (only.equals("clearAndBuildBesideLiquid")) clearAndBuildBesideLiquid(context, server, body);
                if (only.equals("digsUp")) {
                    digsUpThroughSolidStone(context, server, body);
                    digsUpFromAPillarInACave(context, server, body);
                }
                if (!only.isEmpty()) return;
                heldItemSurvivesBaritone(context, server, body);
                bucketFillsFromSource(context, server, body);
                seagrassIsNoWaterSourceInReach(context, server, body);
                waterPouredThroughAFloorFace(context, server, body);
                flintLightsTheCellAbove(context, server, body);
                calmNeutralMobsAreNotHostile(context, server, body);
                engageDrawsTheBestWeapon(context, server, body);
                aLeftoverScreenIsClosedFirst(context, server, body);
                smeltInTheBackground(context, server, body);
                digsUpThroughSolidStone(context, server, body);
                digsUpFromAPillarInACave(context, server, body);
                lavaFlowTowardANetherStandIsReported(context, server, body);
                burningBodyStepsIntoFlowingWater(context, server, body);
                leavesLavaWhenTheNamedExitTurnedToLava(context, server, body);
                // Last: the player leaves it burning.
                leavesLavaOntoTheReportedExit(context, server, body);
            }
        }
    }

    private static void closeMeleeExposure(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty easy");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:diamond_sword");
        standAt(context, server, new BlockPos(X + 3, Y, Z + 4));
        server.runCommand("summon minecraft:piglin " + (X + 5) + ".5 " + Y + " " + (Z + 4) + ".5"
            + " {NoAI:1b,IsImmuneToZombification:1b,PersistenceRequired:1b,equipment:{mainhand:{id:\"minecraft:golden_sword\",count:1}}}");
        String target = "@e[type=minecraft:piglin,limit=1,sort=nearest]";
        context.waitFor(client -> !client.level.getEntitiesOfClass(net.minecraft.world.entity.monster.piglin.Piglin.class,
            client.player.getBoundingBox().inflate(8)).isEmpty(), 100);
        String id = context.computeOnClient(client -> client.level.getEntitiesOfClass(net.minecraft.world.entity.monster.piglin.Piglin.class,
            client.player.getBoundingBox().inflate(8)).getFirst().getStringUUID());
        JsonObject exposure = null;
        boolean reaches = false;
        for (int attempt = 0; attempt < 10 && !reaches; attempt++) {
            context.waitTicks(5);
            exposure = body.state().getAsJsonObject("exposure_here");
            if (exposure == null) continue;
            for (var value : exposure.getAsJsonArray("sources")) {
                var source = value.getAsJsonObject();
                reaches |= id.equals(source.get("id").getAsString()) && "melee".equals(source.get("way").getAsString())
                    && source.get("earliest_s").getAsDouble() <= 2.0 && source.get("health").getAsDouble() > 0.0;
            }
        }
        check(reaches, "the nearby sword wielder has no melee exposure before the first blow: " + exposure);
        server.runCommand("data merge entity " + target + " {NoAI:0b}");
        context.waitFor(client -> client.player.getHealth() < 20, 120);
        JsonObject struck = body.state().getAsJsonObject("hurt_source");
        check(struck != null && struck.has("id") && id.equals(struck.get("id").getAsString()), "expected a blow from " + id + ": " + struck);
        JsonObject fight = body.command("engageEntity", params("target_id", id), 220);
        check("completed".equals(fight.get("status").getAsString()), "fight ended " + fight);
        System.out.println("MINEBOT_NAVIGATION PASS closeMeleeExposure");
    }

    private static void walkAroundGroundFire(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int x = X + 7, z = Z + 4;
        for (String fire : new String[]{"fire", "soul_fire"}) {
            server.runCommand("setblock " + x + " " + (Y - 1) + " " + z + " minecraft:"
                + (fire.equals("fire") ? "netherrack" : "soul_soil"));
            server.runCommand("setblock " + x + " " + Y + " " + z + " minecraft:" + fire);
            standAt(context, server, new BlockPos(x - 2, Y, z));
            BlockPos flame = new BlockPos(x, Y, z);
            context.waitFor(client -> client.level.getBlockState(flame).is(net.minecraft.tags.BlockTags.FIRE), 100);
            JsonObject result = body.awaitCommand(body.startObjective("goto:" + (x + 5) + ":" + Y + ":" + z, 180), 220);
            check("completed".equals(result.get("status").getAsString()), "route past " + fire + " ended " + result);
            check(context.computeOnClient(client -> !client.player.isOnFire() && client.player.getHealth() == 20
                && client.level.getBlockState(flame).is(net.minecraft.tags.BlockTags.FIRE)), "walk did not safely skirt " + fire);
            server.runCommand("setblock " + x + " " + Y + " " + z + " minecraft:air");
        }
        System.out.println("MINEBOT_NAVIGATION PASS walkAroundGroundFire");
    }

    private static boolean containsEdge(baritone.pathing.path.PathExecutor executor, BlockPos from, BlockPos to) {
        return executor.getPath().movements().stream().anyMatch(move -> move.getSrc().equals(from) && move.getDest().equals(to));
    }

    private static void sidePlaceAscend(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int y = Y + 12, z = Z + 3;
        BlockPos from = new BlockPos(X + 3, y, z), to = from.east().above(), place = to.below();
        server.runCommand(fill(X - 2, y - 4, z - 3, X + 9, y + 4, z + 12, "air"));
        server.runCommand(fill(X, y - 1, z, X + 3, y - 1, z, "bedrock"));
        server.runCommand(fill(X + 5, y, z, X + 8, y, z, "bedrock"));
        server.runCommand("setblock " + place.getX() + " " + y + " " + (z - 1) + " minecraft:bedrock");
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:cobblestone 32");
        String goal = "goto:" + (X + 7) + ":" + (y + 1) + ":" + z;
        BlockPos start = new BlockPos(X, y, z);
        standAt(context, server, start);
        context.waitFor(client -> countItem(client, "cobblestone") == 32, 80);
        JsonObject placed = body.awaitCommand(body.startObjective(goal, 200), 240);
        check("completed".equals(placed.get("status").getAsString()) && context.computeOnClient(client ->
            client.level.getBlockState(place).is(net.minecraft.world.level.block.Blocks.COBBLESTONE)), "side placement failed: " + placed);

        // Add a longer bypass, then simulate a brief drop below the launch cell during the preferred step.
        server.runCommand(fill(X, y - 1, z + 1, X, y - 1, z + 9, "bedrock"));
        server.runCommand(fill(X, y, z + 10, X + 8, y, z + 10, "bedrock"));
        server.runCommand(fill(X + 8, y, z + 1, X + 8, y, z + 9, "bedrock"));
        server.runCommand("setblock " + place.getX() + " " + y + " " + z + " minecraft:air");
        standAt(context, server, start);
        var pathing = BaritoneAPI.getProvider().getPrimaryBaritone().getPathingBehavior();
        String id = body.startObjective(goal, 380);
        var failed = new java.util.concurrent.atomic.AtomicReference<baritone.pathing.path.PathExecutor>();
        context.waitFor(client -> {
            if (!(pathing.getCurrent() instanceof baritone.pathing.path.PathExecutor executor)) return false;
            int index = executor.getPosition();
            if (index >= executor.getPath().movements().size()) return false;
            var movement = executor.getPath().movements().get(index);
            if (!movement.getSrc().equals(from) || !movement.getDest().equals(to)) return false;
            check(client.level.getBlockState(place).isAir(), "climb already placed the support before the failure");
            var position = client.player.position();
            try {
                client.player.setPos(position.x, y - 0.5, position.z);
                executor.onTick();
            } finally {
                client.player.setPos(position);
            }
            failed.set(executor);
            return true;
        }, 100);
        var failure = failed.get().movementFailure();
        check(failure != null && failure.movement().getSrc().equals(from) && failure.movement().getDest().equals(to)
            && "movement_unreachable".equals(failure.reason()), "unexpected failure: " + failure);
        boolean[] sawBypass = {false};
        JsonObject rerouted = body.terminal(id, 420, () -> context.runOnClient(client -> {
            if (pathing.getCurrent() instanceof baritone.pathing.path.PathExecutor executor && executor != failed.get()) {
                check(!containsEdge(executor, from, to), "replanned the same failed movement");
                sawBypass[0] = true;
            }
        }));
        check(sawBypass[0] && "completed".equals(rerouted.get("status").getAsString()), "bypass did not arrive: " + rerouted);
        check(context.computeOnClient(client -> client.level.getBlockState(place).isAir()), "the failed edge was built again");
        System.out.println("MINEBOT_NAVIGATION PASS sidePlaceAscend");
    }

    // Fails if the ranged controller stops resolving its generic target UUID to any Entity.
    private static void rangedAttackRemovesEndCrystal(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:bow");
        server.runCommand("give @p minecraft:arrow 8");
        server.runCommand("setblock " + (X + 15) + " " + (Y - 1) + " " + (Z + 4) + " minecraft:bedrock");
        server.runCommand("summon minecraft:end_crystal " + (X + 15) + ".5 " + (Y + 1) + " " + (Z + 4) + ".5 {ShowBottom:0b}");
        server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "arrow") == 8, 200);
        String crystalId = context.computeOnClient(client -> java.util.stream.StreamSupport.stream(client.level.entitiesForRendering().spliterator(), false)
            .filter(entity -> entity.getType() == net.minecraft.world.entity.EntityType.END_CRYSTAL)
            .findFirst().orElseThrow().getUUID().toString());
        for (var value : body.state().getAsJsonArray("entities")) {
            JsonObject entity = value.getAsJsonObject();
            if (crystalId.equals(entity.get("id").getAsString())) {
                check(entity.has("in_sight") && entity.get("in_sight").getAsBoolean(), "an open crystal is in sight: " + entity);
            }
        }
        JsonObject params = new JsonObject();
        params.addProperty("target_id", crystalId);
        params.addProperty("weapon", "bow");
        params.addProperty("shots", 1);
        params.addProperty("max_range", 24);
        JsonObject terminal = body.command("rangedAttack", params, 500);
        check("completed".equals(terminal.get("status").getAsString()), "rangedAttack ended " + terminal);
        JsonObject shot = awaitShot(context, body, 120);
        check("hit".equals(shot.get("outcome").getAsString()), "the arrow at the crystal: " + shot);
        check(server.computeOnServer(s -> s.overworld().getEntitiesOfClass(net.minecraft.world.entity.boss.enderdragon.EndCrystal.class,
            new net.minecraft.world.phys.AABB(X, Y, Z, X + 32, Y + 8, Z + 16)).isEmpty()),
            "server still has an end crystal after rangedAttack");
    }

    /** Route 2: reach a caged crystal, remove its shell, and return safely. */
    private static void pillarToCagedCrystal(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        server.runCommand("give @p minecraft:cobblestone 24");
        // The Body pillars up just outside the cage's west wall, as a player
        // would beside a caged pillar, and opens the wall facing the crystal.
        int px = X + 7, pz = Z + 4;
        int crystalX = X + 10;
        int crystalY = Y + 21;
        int crystalZ = Z + 4;
        server.runCommand(fill(crystalX, Y, crystalZ, crystalX, Y + 19, crystalZ, "obsidian"));
        server.runCommand("setblock " + crystalX + " " + (Y + 20) + " " + crystalZ + " minecraft:bedrock");
        server.runCommand("summon minecraft:end_crystal " + crystalX + ".5 " + crystalY + " " + crystalZ + ".5 {ShowBottom:0b}");
        for (int dx = -2; dx <= 2; dx++) for (int dy = -1; dy <= 2; dy++) for (int dz = -2; dz <= 2; dz++) {
            if (Math.abs(dx) == 2 || Math.abs(dz) == 2 || dy == 2) {
                server.runCommand("setblock " + (crystalX + dx) + " " + (crystalY + dy) + " "
                    + (crystalZ + dz) + " minecraft:iron_bars");
            }
        }
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "cobblestone") == 24,
            200);
        boolean cageFact = false;
        for (var value : body.state().getAsJsonArray("entities")) {
            JsonObject entity = value.getAsJsonObject();
            if ("end_crystal".equals(entity.get("type").getAsString())) {
                // Behind its bars the crystal is out of sight, as for any creature behind blocks.
                cageFact = entity.has("in_sight") && !entity.get("in_sight").getAsBoolean();
            }
        }
        check(cageFact, "a crystal behind bars was said in sight: " + body.state());
        for (int blocks : new int[] {16, 4}) {
            JsonObject up = new JsonObject();
            up.addProperty("blocks", blocks);
            JsonArray scaffold = new JsonArray();
            scaffold.add("cobblestone");
            up.add("scaffold_blocks", scaffold);
            JsonObject raised = body.command("pillarUp", up, 1200);
            check("completed".equals(raised.get("status").getAsString()), "pillarUp ended " + raised);
        }
        check(context.computeOnClient(client -> client.player.blockPosition().getY()) == Y + 20,
            "Body did not reach the cage height");

        // The bars between the Body and the crystal: the west wall, three
        // wide and three high around the crystal's line.
        java.util.List<BlockPos> opening = new java.util.ArrayList<>();
        for (int dy = -1; dy <= 1; dy++) for (int dz = -1; dz <= 1; dz++) {
            opening.add(new BlockPos(crystalX - 2, crystalY + dy, crystalZ + dz));
        }
        // The same command mine_block_collect sends (cluster_collection.py).
        JsonArray targets = new JsonArray();
        for (BlockPos at : opening) {
            JsonArray target = new JsonArray();
            target.add(at.getX()); target.add(at.getY()); target.add(at.getZ());
            targets.add(target);
        }
        JsonArray ids = new JsonArray();
        ids.add("iron_bars");
        JsonObject mine = new JsonObject();
        mine.add("targets", targets);
        mine.add("expected_block_ids", ids);
        mine.add("expected_item_ids", ids);
        mine.addProperty("timeout_s", 60);
        JsonObject mined = body.command("collectBlocks", mine, 1400);
        // First run: 8 of 9 then resource_cluster_incomplete, said honestly;
        // the caller goes again for what is left, as the Agent would.
        if (!"completed".equals(mined.get("status").getAsString())) {
            JsonArray left = new JsonArray();
            for (BlockPos at : opening) {
                if ("air".equals(block(server, at))) continue;
                JsonArray target = new JsonArray();
                target.add(at.getX()); target.add(at.getY()); target.add(at.getZ());
                left.add(target);
            }
            mine.add("targets", left);
            System.out.println("MINEBOT_END pillarToCagedCrystal retry left=" + left);
            mined = body.command("collectBlocks", mine, 1400);
        }
        check("completed".equals(mined.get("status").getAsString()), "collectBlocks ended " + mined);
        context.waitTicks(10);
        for (BlockPos at : opening) {
            check("air".equals(block(server, at)), "iron bar remained at " + at);
        }

        JsonObject down = new JsonObject();
        down.addProperty("target_y", Y);
        down.addProperty("max_steps", 24);
        down.addProperty("max_clear_fall", 2);
        JsonObject lowered = body.command("digDown", down, 1200);
        check("completed".equals(lowered.get("status").getAsString()), "digDown ended " + lowered);
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getY() == Y, 300);
        float health = context.computeOnClient(client -> client.player.getHealth());
        check(health > 10.0f, "Body returned from the cage with health " + health);
        System.out.println("MINEBOT_END PASS pillarToCagedCrystal bars_removed=true ground_y=" + Y + " health=" + health);
    }

    /**
     * A target out of reach and floating in the air: collectBlocks routes to a
     * floored cell within reach and breaks it from there, rather than standing
     * in the target's cell (pillaring or bridging into the air to get there).
     */
    private static void collectRoutesToStandingCell(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        server.runCommand("give @p minecraft:cobblestone 16");
        BlockPos target = new BlockPos(X + 10, Y + 3, Z + 4);
        server.runCommand("setblock " + target.getX() + " " + target.getY() + " " + target.getZ() + " minecraft:iron_bars");
        server.runCommand("tp @p " + (X + 1) + ".5 " + Y + " " + (Z + 4) + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "cobblestone") == 16
            && client.player.blockPosition().getX() == X + 1, 200);
        JsonArray targets = new JsonArray();
        JsonArray at = new JsonArray();
        at.add(target.getX()); at.add(target.getY()); at.add(target.getZ());
        targets.add(at);
        JsonArray ids = new JsonArray();
        ids.add("iron_bars");
        JsonObject mine = new JsonObject();
        mine.add("targets", targets);
        mine.add("expected_block_ids", ids);
        mine.add("expected_item_ids", ids);
        mine.addProperty("timeout_s", 60);
        JsonObject mined = body.command("collectBlocks", mine, 1400);
        check("completed".equals(mined.get("status").getAsString()), "collectBlocks ended " + mined);
        check("air".equals(block(server, target)), "the floating bar remained at " + target);
        int feetY = context.computeOnClient(client -> client.player.blockPosition().getY());
        int cobble = context.computeOnClient(client -> countItem(client, "cobblestone"));
        check(feetY == Y, "Body left the floor to collect: feet y " + feetY);
        check(cobble == 16, "Body placed blocks to collect: cobblestone " + cobble);
        System.out.println("MINEBOT_END PASS collectRoutesToStandingCell feet_y=" + feetY + " cobblestone=" + cobble
            + " position=" + mined.get("position") + " reason=" + mined.get("reason"));
    }

    private static JsonObject collectOne(BodyIpc body, BlockPos target, String block, String item) {
        JsonArray targets = new JsonArray();
        JsonArray at = new JsonArray();
        at.add(target.getX()); at.add(target.getY()); at.add(target.getZ());
        targets.add(at);
        JsonArray blocks = new JsonArray();
        blocks.add(block);
        JsonArray items = new JsonArray();
        items.add(item);
        JsonObject mine = new JsonObject();
        mine.add("targets", targets);
        mine.add("expected_block_ids", blocks);
        mine.add("expected_item_ids", items);
        mine.addProperty("timeout_s", 90);
        return body.command("collectBlocks", mine, 2000);
    }

    /** Ore in a wall at arm's reach is broken from where the Body stands. */
    private static void collectOreInReach(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        server.runCommand(fill(X + 3, Y, Z + 2, X + 3, Y + 3, Z + 6, "stone"));
        BlockPos ore = new BlockPos(X + 3, Y + 1, Z + 4);
        server.runCommand("setblock " + ore.getX() + " " + ore.getY() + " " + ore.getZ() + " minecraft:coal_ore");
        server.runCommand("tp @p " + (X + 1) + ".5 " + Y + " " + (Z + 4) + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == X + 1, 200);
        BlockPos before = context.computeOnClient(client -> client.player.blockPosition());
        JsonObject mined = collectOne(body, ore, "coal_ore", "coal");
        check("completed".equals(mined.get("status").getAsString()), "collectBlocks ended " + mined);
        check("air".equals(block(server, ore)), "the coal ore remained at " + ore);
        BlockPos after = context.computeOnClient(client -> client.player.blockPosition());
        int coal = context.computeOnClient(client -> countItem(client, "coal"));
        int edits = mined.get("world_edit_count").getAsInt();
        // Broken from where it stood: only the ore changed (the old goal walked
        // into the ore's cell and dug the stone above it too). Walking a step
        // on the floor afterwards to pick the drop up is allowed.
        check(edits == 1, "collecting ore in reach changed " + edits + " blocks: " + mined);
        check(after.getY() == Y && after.getX() < X + 3, "Body left the floor or entered the wall: " + before + " -> " + after);
        check(coal >= 1, "no coal in the inventory: " + mined);
        System.out.println("MINEBOT_END PASS collectOreInReach start=" + before.toShortString() + " feet=" + after.toShortString()
            + " world_edits=" + edits + " coal=" + coal
            + " path_events=" + mined.get("path_events") + " reason=" + mined.get("reason"));
    }

    /**
     * Ore in the ceiling of a closed room, out of reach and with no floored
     * cell within reach of it: the upstream goal is kept and Baritone pillars.
     */
    private static void collectOreInCeiling(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        server.runCommand("give @p minecraft:cobblestone 16");
        // Interior x X+3..X+7, z Z+2..Z+6, feet Y..Y+6; the ceiling layer is Y+7.
        server.runCommand(fill(X + 2, Y - 1, Z + 1, X + 8, Y + 7, Z + 7, "stone") + " hollow");
        BlockPos ore = new BlockPos(X + 5, Y + 7, Z + 4);
        server.runCommand("setblock " + ore.getX() + " " + ore.getY() + " " + ore.getZ() + " minecraft:iron_ore");
        server.runCommand("tp @p " + (X + 5) + ".5 " + Y + " " + (Z + 4) + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "cobblestone") == 16
            && client.player.blockPosition().getX() == X + 5 && client.player.blockPosition().getY() == Y, 200);
        JsonObject mined = collectOne(body, ore, "iron_ore", "raw_iron");
        context.waitFor(client -> client.player.onGround(), 100);
        String below = context.computeOnClient(client -> path(client.level.getBlockState(client.player.getOnPos()).getBlock().asItem().getDefaultInstance()));
        boolean solid = context.computeOnClient(client -> client.level.getBlockState(client.player.getOnPos())
            .isCollisionShapeFullBlock(client.level, client.player.getOnPos()));
        int feetY = context.computeOnClient(client -> client.player.blockPosition().getY());
        int rawIron = context.computeOnClient(client -> countItem(client, "raw_iron"));
        int cobble = context.computeOnClient(client -> countItem(client, "cobblestone"));
        String drops = server.computeOnServer(s -> s.overworld().getEntitiesOfClass(net.minecraft.world.entity.item.ItemEntity.class,
            new net.minecraft.world.phys.AABB(X - 4, Y - 2, Z - 4, X + 14, Y + 12, Z + 12)).stream()
            .map(e -> path(e.getItem()) + "@" + e.blockPosition().toShortString()).toList().toString());
        System.out.println("MINEBOT_END collectOreInCeiling result feet=" + context.computeOnClient(client -> client.player.blockPosition().toShortString())
            + " drops=" + drops + " edits=" + mined.get("world_edit_count") + " cobblestone=" + cobble + " raw_iron=" + rawIron);
        server.runCommand(fill(X + 2, Y, Z + 1, X + 8, Y + 7, Z + 7, "air"));
        check("completed".equals(mined.get("status").getAsString()), "collectBlocks ended " + mined);
        check("air".equals(block(server, ore)), "the iron ore remained at " + ore);
        check(rawIron >= 1, "no raw iron in the inventory: " + mined);
        check(solid, "Body did not end on solid ground: on " + below + " feet y " + feetY);
        System.out.println("MINEBOT_END PASS collectOreInCeiling feet_y=" + feetY + " on=" + below + " raw_iron=" + rawIron
            + " cobblestone=" + cobble + " reason=" + mined.get("reason"));
    }

    /** The dragon's head takes the whole blow, its other parts a quarter plus
     * one: engaged, the Body strikes the head. */
    private static void dragonHeadMelee(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:diamond_sword");
        int px = X + 3, pz = Z + 4;
        server.runCommand("tp @p " + (px - 2) + ".5 " + Y + " " + pz + ".5");
        server.runCommand("summon minecraft:ender_dragon " + (px + 9.5) + " " + (Y + 1) + " " + pz + " {NoAI:1b,Health:200.0f}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).isEmpty(), 200);
        context.waitTicks(20);
        // A dragon without AI never places its parts (they stay at 0 0 0): the
        // head is set where a perched one lowers it, on server and client alike.
        double hx = px + 3.5, hy = Y + 0.6, hz = pz + 0.5;
        server.computeOnServer(s -> {
            for (var d : s.overworld().getEntitiesOfClass(net.minecraft.world.entity.boss.enderdragon.EnderDragon.class,
                    new net.minecraft.world.phys.AABB(X - 16, Y - 8, Z - 16, X + 32, Y + 24, Z + 32))) {
                d.head.setPos(hx, hy, hz);
                // Perched: the Body goes in only to a sitting dragon.
                d.getPhaseManager().setPhase(net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase.SITTING_SCANNING);
            }
            return null;
        });
        context.waitTicks(5);
        context.runOnClient(client -> {
            for (var e : client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
                    entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon))
                ((net.minecraft.world.entity.boss.enderdragon.EnderDragon) e).head.setPos(hx, hy, hz);
        });
        JsonObject dragon = null;
        for (var value : body.state().getAsJsonArray("entities")) {
            JsonObject candidate = value.getAsJsonObject();
            if ("ender_dragon".equals(candidate.get("type").getAsString())) dragon = candidate;
        }
        check(dragon != null, "dragon was not observed");
        System.out.println("MINEBOT_DHM head_pos=" + dragon.get("head_pos") + " pos=" + dragon.get("pos"));
        JsonObject params = new JsonObject();
        params.addProperty("target_uuid", dragon.get("id").getAsString());
        params.addProperty("timeout_ticks", 200);
        JsonObject terminal = body.command("engageEntity", params, 400);
        double after = server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.boss.enderdragon.EnderDragon.class,
            new net.minecraft.world.phys.AABB(X - 16, Y - 8, Z - 16, X + 32, Y + 24, Z + 32)).stream()
                .findFirst().map(net.minecraft.world.entity.boss.enderdragon.EnderDragon::getHealth).orElse(0.0f));
        server.runCommand("kill @e[type=minecraft:ender_dragon]");
        int attacks = terminal.has("attacks") ? terminal.get("attacks").getAsInt() : 0;
        int head = terminal.has("head_blows") ? terminal.get("head_blows").getAsInt() : 0;
        double damage = 200.0 - after;
        // A body blow with a diamond sword is 7/4+1 = 2.75; on the head 7.
        check(attacks >= 3 && damage / attacks >= 6.0, "blows did not land on the head: " + attacks + " blows, "
            + damage + " damage, terminal " + terminal);
        System.out.println("MINEBOT_END PASS dragonHeadMelee attacks=" + attacks + " head_blows=" + head + " damage=" + damage);
    }

    /**
     * The dragon shoots only while it swoops at what it targets: off its
     * perch in any other phase (circling, landing, charging) its fact says
     * no shot, and in the swoop the shot with its 64 blocks.
     */
    private static void dragonShootsOnlySwooping(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        int px = X + 3, pz = Z + 4;
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        server.runCommand("summon minecraft:ender_dragon " + (px + 12.5) + " " + (Y + 6) + " " + pz + " {NoAI:1b,Health:200.0f}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(32),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).isEmpty(), 200);
        StringBuilder said = new StringBuilder();
        try {
            for (var phase : java.util.List.of(net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase.HOLDING_PATTERN,
                    net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase.CHARGING_PLAYER,
                    net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase.STRAFE_PLAYER)) {
                context.runOnClient(client -> {
                    for (var e : client.level.getEntities(client.player, client.player.getBoundingBox().inflate(32),
                            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon))
                        ((net.minecraft.world.entity.boss.enderdragon.EnderDragon) e).getPhaseManager().setPhase(phase);
                });
                context.waitTicks(10);
                JsonObject dragon = null;
                for (var value : body.state().getAsJsonArray("entities")) {
                    JsonObject candidate = value.getAsJsonObject();
                    if ("ender_dragon".equals(candidate.get("type").getAsString())) dragon = candidate;
                }
                check(dragon != null, "dragon was not observed");
                boolean shoots = dragon.has("shoots");
                said.append(phase).append(" shoots=").append(shoots ? dragon.get("shoots") : "none").append("; ");
                boolean swoops = phase == net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase.STRAFE_PLAYER;
                check(shoots == swoops && (!swoops || dragon.getAsJsonObject("shoots").get("range").getAsDouble() == 64.0),
                    "the dragon's shot fact by phase: " + said);
            }
            System.out.println("MINEBOT_END PASS dragonShootsOnlySwooping " + said);
        } finally {
            server.runCommand("kill @e[type=minecraft:ender_dragon]");
        }
    }

    /**
     * A perched dragon struck at the head rises after two blows: the Body
     * strikes no more, gets three blocks or more farther off its wings, and
     * keeps to the floor.
     */
    private static void dragonRisesBodyLeaves(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:diamond_sword");
        int px = X + 3, pz = Z + 4;
        server.runCommand("tp @p " + (px - 2) + ".5 " + Y + " " + pz + ".5");
        server.runCommand("summon minecraft:ender_dragon " + (px + 9.5) + " " + (Y + 1) + " " + pz + " {NoAI:1b,Health:200.0f}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).isEmpty(), 200);
        context.waitTicks(20);
        double hx = px + 3.5, hy = Y + 0.6, hz = pz + 0.5;
        java.util.function.Function<net.minecraft.server.MinecraftServer, java.util.List<net.minecraft.world.entity.boss.enderdragon.EnderDragon>> dragons =
            s -> s.overworld().getEntitiesOfClass(net.minecraft.world.entity.boss.enderdragon.EnderDragon.class,
                new net.minecraft.world.phys.AABB(X - 16, Y - 8, Z - 16, X + 32, Y + 24, Z + 32));
        server.computeOnServer(s -> {
            for (var d : dragons.apply(s)) {
                d.head.setPos(hx, hy, hz);
                d.getPhaseManager().setPhase(net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase.SITTING_SCANNING);
            }
            return null;
        });
        context.waitTicks(5);
        context.runOnClient(client -> {
            for (var e : client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
                    entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon))
                ((net.minecraft.world.entity.boss.enderdragon.EnderDragon) e).head.setPos(hx, hy, hz);
        });
        String id = server.computeOnServer(s -> dragons.apply(s).getFirst().getUUID().toString());
        JsonObject params = new JsonObject();
        params.addProperty("target_uuid", id);
        params.addProperty("timeout_ticks", 160);
        float[] rose = {-1.0f};
        double[] from = {0.0, 0.0};
        double[] low = {Y};
        int[] after = {0};
        String work = body.startCommand("engageEntity", params, 200);
        JsonObject terminal = body.terminal(work, 260, () -> {
            float health = server.computeOnServer(s -> dragons.apply(s).stream().findFirst()
                .map(net.minecraft.world.entity.boss.enderdragon.EnderDragon::getHealth).orElse(0.0f));
            double[] at = context.computeOnClient(client -> new double[] {client.player.getX(), client.player.getY(), client.player.getZ()});
            low[0] = Math.min(low[0], at[1]);
            if (rose[0] < 0.0f && health <= 200.0f - 10.0f) {
                rose[0] = health;
                from[0] = Math.hypot(at[0] - (px + 9.5), at[2] - pz);
                server.computeOnServer(s -> {
                    for (var d : dragons.apply(s))
                        d.getPhaseManager().setPhase(net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase.TAKEOFF);
                    return null;
                });
            } else if (rose[0] >= 0.0f) {
                from[1] = Math.max(from[1], Math.hypot(at[0] - (px + 9.5), at[2] - pz));
                if (health < rose[0] - 0.01f) after[0]++;
            }
        });
        server.runCommand("kill @e[type=minecraft:ender_dragon]");
        check(rose[0] >= 0.0f && after[0] == 0 && from[1] >= from[0] + 3.0 && low[0] >= Y - 0.5,
            "a dragon rising from its perch: rose_at_health=" + rose[0] + " blows_after=" + after[0] + " distance " + from[0]
            + " -> " + from[1] + " lowest_y=" + low[0] + " " + terminal.get("status") + " " + terminal.get("reason"));
        System.out.println("MINEBOT_END PASS dragonRisesBodyLeaves distance " + from[0] + " -> " + from[1] + " blows_after=" + after[0]);
    }

    /** End-to-end local fixture for the observation -> gaze -> safe-roof melee path.
     * The test proves killing, not pearl RNG: the vanilla pearl drop is intentionally
     * not made deterministic by the fixture. */
    private static void watchAndKillEnderman(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty easy");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:diamond_sword");
        arena(server);
        int px = X + 3, pz = Z + 4;
        // Two-block roof over the player; the target stands just beyond its edge.
        server.runCommand(fill(px, Y + 2, pz - 1, px + 2, Y + 2, pz + 1, "stone"));
        server.runCommand("tp @p " + (px + 1) + ".5 " + Y + " " + pz + ".5");
        server.runCommand("summon minecraft:enderman " + (px + 3) + ".5 " + Y + " " + pz + ".5 {NoAI:1b,PersistenceRequired:1b}");
        context.waitFor(client -> client.player.onGround()
            && !client.level.getEntitiesOfClass(net.minecraft.world.entity.monster.EnderMan.class,
                client.player.getBoundingBox().inflate(8)).isEmpty(), 120);
        String id = context.computeOnClient(client -> client.level
            .getEntitiesOfClass(net.minecraft.world.entity.monster.EnderMan.class,
                client.player.getBoundingBox().inflate(8)).getFirst().getStringUUID());

        JsonArray target = new JsonArray();
        target.add(px + 3.5); target.add(Y + 2.5); target.add(pz + 0.5);
        JsonObject gaze = new JsonObject();
        gaze.add("target", target);
        JsonObject looked = body.primitive("lookAt", gaze);
        context.waitTicks(10);
        JsonObject fight = body.command("engageEntity", params("target_uuid", id), 300);
        context.waitFor(client -> client.level.getEntitiesOfClass(net.minecraft.world.entity.monster.EnderMan.class,
            client.player.getBoundingBox().inflate(16)).isEmpty(), 180);
        boolean dead = server.computeOnServer(s -> s.overworld()
            .getEntitiesOfClass(net.minecraft.world.entity.monster.EnderMan.class,
                new net.minecraft.world.phys.AABB(px - 8, Y - 2, pz - 8, px + 16, Y + 8, pz + 8)).isEmpty());
        check(looked.get("success").getAsBoolean() && dead
            && fight.has("status") && fight.get("status").getAsString().equals("completed"),
            "watch/kill failed: gaze=" + looked + " fight=" + fight + " dead=" + dead);
        System.out.println("MINEBOT_END PASS watchAndKillEnderman id=" + id + " fight=" + fight.get("reason"));
    }

    /** Standing with its eyes on a calm enderman's face, the Body looks away
     * before the enderman turns on it. */
    private static void eyesOffEnderman(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty easy");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        int px = X + 3, pz = Z + 4;
        // An enderman held still 8 blocks east (glass would hide its eyes);
        // the Body faces them.
        server.runCommand("summon minecraft:enderman " + (px + 8) + ".5 " + Y + " " + pz + ".5 {NoAI:1b}");
        double pitch = -Math.toDegrees(Math.atan2(2.55 - 1.62, 8.0));
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5 -90 " + String.format(java.util.Locale.ROOT, "%.2f", pitch));
        // The Agent's setting: without it the eyes are free.
        body.command("setGaze", offFaces(true), 40);
        context.waitTicks(60);
        float after = context.computeOnClient(client -> client.player.getXRot());
        // The use packet carries the eyes too: eyes turned on the enderman
        // and an item used at once, the packet goes out with them off it.
        float onUse = context.computeOnClient(client -> {
            client.player.setXRot((float) pitch);
            client.gameMode.useItem(client.player, net.minecraft.world.InteractionHand.MAIN_HAND);
            return client.player.getXRot();
        });
        boolean calm = server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.monster.EnderMan.class,
            new net.minecraft.world.phys.AABB(X - 16, Y - 8, Z - 16, X + 48, Y + 24, Z + 48)).stream()
                .allMatch(e -> e.getTarget() == null && !e.isCreepy()));
        body.command("setGaze", offFaces(false), 40);
        server.runCommand("kill @e[type=!player]");
        server.runCommand("difficulty peaceful");
        check(calm && Math.abs(after - pitch) > 10.0, "the Body kept its eyes on the enderman: pitch " + after + " calm " + calm);
        check(Math.abs(onUse - pitch) > 10.0, "an item used with eyes on the enderman kept them there: pitch " + onUse);
        System.out.println("MINEBOT_END PASS eyesOffEnderman pitch " + String.format("%.1f", pitch) + " -> " + after);
    }

    /** A calm enderman standing in the line of a shot: the Body does not
     * look it in the eyes, holds the bow off its face and says so; the
     * enderman stays calm. */
    private static void stareGuard(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty easy");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:bow");
        server.runCommand("give @p minecraft:arrow 16");
        int px = X + 3, pz = Z + 4;
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5 -90 0");
        int[] at = {px + 16, Y + 8, pz};
        server.runCommand(fill(at[0], Y, at[2], at[0], at[1] - 1, at[2], "obsidian"));
        server.runCommand("summon minecraft:end_crystal " + at[0] + ".5 " + at[1] + " " + at[2] + ".5 {ShowBottom:0b}");
        // Its eyes on the line from the Body's eyes to the crystal, halfway.
        server.runCommand(fill(px + 8, Y, pz, px + 8, Y + 2, pz, "obsidian"));
        server.runCommand("summon minecraft:enderman " + (px + 8) + ".5 " + (Y + 3) + " " + pz + ".5 {NoAI:1b}");
        context.waitFor(client -> crystalNear(client, at) != null && client.player.onGround(), 100);
        context.waitTicks(10);
        String id = context.computeOnClient(client -> crystalNear(client, at).getUUID().toString());
        JsonObject params = new JsonObject();
        params.addProperty("target_id", id);
        params.addProperty("weapon", "bow");
        params.addProperty("max_range", 40);
        body.command("setGaze", offFaces(true), 40);
        JsonObject terminal = body.command("rangedAttack", params, 300);
        body.command("setGaze", offFaces(false), 40);
        boolean calm = server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.monster.EnderMan.class,
            new net.minecraft.world.phys.AABB(X - 16, Y - 8, Z - 16, X + 48, Y + 24, Z + 48)).stream()
                .allMatch(e -> e.getTarget() == null && !e.isCreepy()));
        boolean crystal = context.computeOnClient(client -> crystalNear(client, at) != null);
        server.runCommand("kill @e[type=!player]");
        server.runCommand(fill(px + 8, Y, pz, px + 8, Y + 2, pz, "air"));
        server.runCommand(fill(at[0], Y, at[2], at[0], at[1] - 1, at[2], "air"));
        check(calm, "the enderman in the line was angered: " + terminal);
        check("enderman_in_line".equals(terminal.get("reason").getAsString()) && terminal.has("enderman_in_line") && crystal,
            "the shot was not held off the enderman: " + terminal);
        System.out.println("MINEBOT_END PASS stareGuard " + terminal.get("enderman_in_line"));
    }

    /** Arrows at the dragon go to its head: there they do full damage.
     * Its other parts stay where a dragon without
     * AI leaves them, far off, so only a shot at the head can hurt it. */
    private static void dragonHeadArrow(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:bow");
        server.runCommand("give @p minecraft:arrow 16");
        int px = X + 3, pz = Z + 4;
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        server.runCommand("summon minecraft:ender_dragon " + (px + 9.5) + " " + (Y + 1) + " " + pz + " {NoAI:1b,Health:200.0f}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).isEmpty(), 200);
        context.waitTicks(20);
        double hx = px + 14.5, hy = Y + 5.0, hz = pz + 6.5;
        server.computeOnServer(s -> {
            for (var d : s.overworld().getEntitiesOfClass(net.minecraft.world.entity.boss.enderdragon.EnderDragon.class,
                    new net.minecraft.world.phys.AABB(X - 16, Y - 8, Z - 16, X + 32, Y + 24, Z + 32))) d.head.setPos(hx, hy, hz);
            return null;
        });
        context.runOnClient(client -> {
            for (var e : client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
                    entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon))
                ((net.minecraft.world.entity.boss.enderdragon.EnderDragon) e).head.setPos(hx, hy, hz);
        });
        String id = context.computeOnClient(client -> client.level.getEntities(client.player,
            client.player.getBoundingBox().inflate(24),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).get(0).getUUID().toString());
        JsonObject params = new JsonObject();
        params.addProperty("target_uuid", id);
        params.addProperty("weapon", "bow");
        params.addProperty("expected_shots", 1);
        params.addProperty("max_range", 40);
        for (int i = 0; i < 3; i++) {
            body.command("rangedAttack", params, 300);
            context.waitTicks(30);
        }
        double after = server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.boss.enderdragon.EnderDragon.class,
            new net.minecraft.world.phys.AABB(X - 16, Y - 8, Z - 16, X + 32, Y + 24, Z + 32)).stream()
                .findFirst().map(net.minecraft.world.entity.boss.enderdragon.EnderDragon::getHealth).orElse(0.0f));
        server.runCommand("kill @e[type=minecraft:ender_dragon]");
        server.runCommand("kill @e[type=minecraft:arrow]");
        check(200.0 - after >= 12.0, "arrows did not reach the head: damage " + (200.0 - after));
        System.out.println("MINEBOT_END PASS dragonHeadArrow damage=" + (200.0 - after));
    }

    /** A dragon that stands still, sitting, is struck on its head. (Holding
     * out of its push reach while it moves faster than a chase cannot be
     * staged here: a dragon without AI is never seen moving by the client;
     * the live End runs show it.) */
    private static void dragonWaitsForPerch(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:diamond_sword");
        int px = X + 3, pz = Z + 4;
        server.runCommand("tp @p " + (px + 4) + ".5 " + Y + " " + pz + ".5");
        server.runCommand("summon minecraft:ender_dragon " + (px + 9.5) + " " + (Y + 1) + " " + pz + " {NoAI:1b,Health:200.0f}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).isEmpty(), 200);
        context.waitTicks(20);
        double hx = px + 4.5, hy = Y + 0.6, hz = pz + 6.5;
        java.util.function.Consumer<Boolean> place = sit -> {
            server.computeOnServer(s -> {
                for (var d : s.overworld().getEntitiesOfClass(net.minecraft.world.entity.boss.enderdragon.EnderDragon.class,
                        new net.minecraft.world.phys.AABB(X - 16, Y - 8, Z - 16, X + 32, Y + 24, Z + 32))) {
                    d.head.setPos(hx, hy, hz);
                    d.getPhaseManager().setPhase(sit
                        ? net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase.SITTING_SCANNING
                        : net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase.HOLDING_PATTERN);
                }
                return null;
            });
            context.waitTicks(5);
            context.runOnClient(client -> {
                for (var e : client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
                        entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon))
                    ((net.minecraft.world.entity.boss.enderdragon.EnderDragon) e).head.setPos(hx, hy, hz);
            });
        };
        place.accept(false);
        String id = context.computeOnClient(client -> client.level.getEntities(client.player,
            client.player.getBoundingBox().inflate(24),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).get(0).getUUID().toString());
        JsonObject params = new JsonObject();
        params.addProperty("target_uuid", id);
        params.addProperty("timeout_ticks", 400);
        String action = body.startCommand("engageEntity", params, 600);
        context.waitTicks(20);
        place.accept(true);
        JsonObject terminal = body.awaitCommand(action, 600);
        double after = server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.boss.enderdragon.EnderDragon.class,
            new net.minecraft.world.phys.AABB(X - 16, Y - 8, Z - 16, X + 32, Y + 24, Z + 32)).stream()
                .findFirst().map(net.minecraft.world.entity.boss.enderdragon.EnderDragon::getHealth).orElse(0.0f));
        server.runCommand("kill @e[type=minecraft:ender_dragon]");
        check(after <= 200.0 - 14.0 && terminal.has("head_blows"), "sitting, the dragon was not struck on the head: health "
            + after + " terminal " + terminal);
        System.out.println("MINEBOT_END PASS dragonWaitsForPerch after=" + after);
    }

    /** A dragon perched 9 blocks off, its head over the ground, and its breath
     * lying before the head for 4 seconds: engaged, the Body walks up, waits at
     * the cloud's edge and strikes the head once the cloud is gone. Standing
     * where it was, the fight ended target_out_of_reach without a blow. */
    private static void dragonPerchFromAfar(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:diamond_sword");
        server.runCommand("effect clear @p");
        int px = X + 3, pz = Z + 4;
        server.runCommand("tp @p " + (px - 6) + ".5 " + Y + " " + pz + ".5");
        server.runCommand("summon minecraft:ender_dragon " + (px + 9.5) + " " + (Y + 1) + " " + pz + " {NoAI:1b,Health:200.0f}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).isEmpty(), 200);
        context.waitTicks(20);
        double hx = px + 3.5, hy = Y + 2.0, hz = pz + 0.5;
        java.util.function.Function<net.minecraft.server.MinecraftServer, java.util.List<net.minecraft.world.entity.boss.enderdragon.EnderDragon>> dragons =
            s -> s.overworld().getEntitiesOfClass(net.minecraft.world.entity.boss.enderdragon.EnderDragon.class,
                new net.minecraft.world.phys.AABB(X - 16, Y - 8, Z - 16, X + 32, Y + 24, Z + 32));
        server.computeOnServer(s -> {
            for (var d : dragons.apply(s)) {
                d.head.setPos(hx, hy, hz);
                d.getPhaseManager().setPhase(net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase.SITTING_FLAMING);
            }
            return null;
        });
        context.waitTicks(5);
        context.runOnClient(client -> {
            for (var e : client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
                    entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon))
                ((net.minecraft.world.entity.boss.enderdragon.EnderDragon) e).head.setPos(hx, hy, hz);
        });
        server.runCommand("summon minecraft:area_effect_cloud " + (px + 1.5) + " " + Y + " " + pz
            + ".5 {Radius:3.0f,Duration:80,WaitTime:0,ReapplicationDelay:20,custom_particle:{type:\"minecraft:dragon_breath\"},"
            + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0}]}}");
        context.waitTicks(3);
        double across = context.computeOnClient(client -> Math.hypot(client.player.getX() - hx, client.player.getZ() - hz));
        float before = context.computeOnClient(client -> client.player.getHealth());
        String id = server.computeOnServer(s -> dragons.apply(s).getFirst().getUUID().toString());
        JsonObject params = new JsonObject();
        params.addProperty("target_uuid", id);
        params.addProperty("timeout_ticks", 300);
        JsonObject terminal = body.command("engageEntity", params, 360);
        float health = server.computeOnServer(s -> dragons.apply(s).stream().findFirst()
            .map(net.minecraft.world.entity.boss.enderdragon.EnderDragon::getHealth).orElse(0.0f));
        float after = context.computeOnClient(client -> client.player.getHealth());
        server.runCommand("kill @e[type=minecraft:ender_dragon]");
        server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
        server.runCommand("effect clear @p");
        String reason = terminal.has("reason") ? terminal.get("reason").getAsString() : "?";
        int head = terminal.has("head_blows") ? terminal.get("head_blows").getAsInt() : 0;
        String said = String.format(java.util.Locale.ROOT, "across=%.1f reason=%s head_blows=%d dragon=%.1f body %.1f->%.1f",
            across, reason, head, health, before, after);
        check(across > 8.5 && head >= 1 && health < 200.0f && before - after <= 6.5,
            "a perched dragon 9 blocks off was not struck on the head: " + said + " terminal " + terminal);
        System.out.println("MINEBOT_END PASS dragonPerchFromAfar " + said);
    }

    /** A sitting dragon breathing: its cloud lies before its head and the
     * Body stands in it. Engaged, the Body steps out of the cloud first and
     * waits outside it, striking what part it reaches, and loses at most one
     * blow of the breath. */
    private static void dragonBreathMelee(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:diamond_sword");
        server.runCommand("effect clear @p");
        int px = X + 3, pz = Z + 4;
        server.runCommand("summon minecraft:ender_dragon " + (px + 9.5) + " " + (Y + 1) + " " + pz + " {NoAI:1b,Health:200.0f}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).isEmpty(), 200);
        double hx = px + 4.5, hy = Y + 0.6, hz = pz + 0.5;
        server.computeOnServer(s -> {
            for (var d : s.overworld().getEntitiesOfClass(net.minecraft.world.entity.boss.enderdragon.EnderDragon.class,
                    new net.minecraft.world.phys.AABB(X - 16, Y - 8, Z - 16, X + 32, Y + 24, Z + 32))) {
                d.head.setPos(hx, hy, hz);
                d.getPhaseManager().setPhase(net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase.SITTING_SCANNING);
            }
            return null;
        });
        context.waitTicks(5);
        context.runOnClient(client -> {
            for (var e : client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
                    entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon))
                ((net.minecraft.world.entity.boss.enderdragon.EnderDragon) e).head.setPos(hx, hy, hz);
        });
        server.runCommand("summon minecraft:area_effect_cloud " + (px + 2.5) + " " + Y + " " + pz
            + ".5 {Radius:3.5f,Duration:600,ReapplicationDelay:20,custom_particle:{type:\"minecraft:dragon_breath\"},"
            + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0}]}}");
        server.runCommand("tp @p " + (px + 2) + ".5 " + Y + " " + pz + ".5");
        context.waitTicks(3);
        float before = context.computeOnClient(client -> client.player.getHealth());
        String id = context.computeOnClient(client -> client.level.getEntities(client.player,
            client.player.getBoundingBox().inflate(24),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).get(0).getUUID().toString());
        JsonObject params = new JsonObject();
        params.addProperty("target_uuid", id);
        params.addProperty("timeout_ticks", 160);
        JsonObject terminal = body.command("engageEntity", params, 200);
        JsonObject left = lastInstinct(body.state());
        double out = context.computeOnClient(client -> Math.hypot(client.player.getX() - (px + 2.5), client.player.getZ() - (pz + 0.5)));
        float after = context.computeOnClient(client -> client.player.getHealth());
        server.runCommand("kill @e[type=minecraft:ender_dragon]");
        server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
        server.runCommand("effect clear @p");
        check(out > 3.5 + 0.3 && before - after <= 6.5 && left != null && "leave_hurt".equals(left.get("kind").getAsString()),
            "in the breath the Body did not step out and stay out: " + String.format("%.1f", out) + " blocks from it, health "
            + before + " -> " + after + " last instinct " + left + " terminal " + terminal);
        System.out.println("MINEBOT_END PASS dragonBreathMelee out=" + String.format("%.1f", out) + " health " + before + "->" + after);
    }

    /** An enderman angry at something else is not a threat to the Body; struck
     * by the Body, it is. */
    private static void endermanAngryElsewhere(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:diamond_sword");
        int px = X + 3, pz = Z + 4;
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        server.runCommand("difficulty easy");
        server.runCommand("summon minecraft:villager " + (px + 8.5) + " " + Y + " " + (pz + 0.5)
            + " {NoAI:1b,Invulnerable:1b,UUID:[I;11,22,33,44]}");
        server.runCommand("summon minecraft:enderman " + (px + 4.5) + " " + Y + " " + (pz + 0.5)
            + " {UUID:[I;55,66,77,88],angry_at:[I;11,22,33,44],anger_end_time:999999999L}");
        server.runCommand("effect give @e[type=minecraft:enderman] minecraft:slowness infinite 255 true");
        context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
            entity -> entity instanceof net.minecraft.world.entity.monster.EnderMan e && e.isCreepy()).size() == 1, 200);
        JsonObject seen = null;
        for (var value : body.state().getAsJsonArray("entities")) {
            JsonObject candidate = value.getAsJsonObject();
            if ("enderman".equals(candidate.get("type").getAsString())) seen = candidate;
        }
        check(seen != null, "enderman not observed");
        check(!seen.get("hostile").getAsBoolean() && seen.has("angry_elsewhere") && !seen.get("aggressive").getAsBoolean(),
            "an enderman angry at a villager was said a threat: " + seen);
        JsonObject params = new JsonObject();
        params.addProperty("target_uuid", seen.get("id").getAsString());
        params.addProperty("timeout_ticks", 30);
        body.command("engageEntity", params, 200);
        context.waitTicks(10);
        JsonObject struck = null;
        for (var value : body.state().getAsJsonArray("entities")) {
            JsonObject candidate = value.getAsJsonObject();
            if ("enderman".equals(candidate.get("type").getAsString())) struck = candidate;
        }
        server.runCommand("kill @e[type=!player]");
        server.runCommand("difficulty peaceful");
        check(struck == null || struck.get("hostile").getAsBoolean() || struck.get("health").getAsDouble() <= 0.0,
            "an enderman the Body struck was not said hostile: " + struck);
        System.out.println("MINEBOT_END PASS endermanAngryElsewhere before=" + seen.get("hostile") + " after="
            + (struck == null ? "gone" : struck.get("hostile")));
    }

    /** No arrow reaches the crystal from under a roof behind a wall: the
     * shot is not loosed, and the result says the nearest ground from which
     * one does; shot from there, the crystal goes. */
    private static void clearShotSpot(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:bow");
        server.runCommand("give @p minecraft:arrow 16");
        int px = X + 3, pz = Z + 4;
        server.runCommand(fill(px - 2, Y + 3, pz - 2, px + 2, Y + 3, pz + 2, "stone"));
        server.runCommand(fill(px + 2, Y, pz - 1, px + 2, Y + 2, pz + 1, "obsidian"));
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        int[] at = {px + 9, Y, pz};
        server.runCommand("summon minecraft:end_crystal " + at[0] + ".5 " + at[1] + " " + at[2] + ".5 {ShowBottom:0b}");
        context.waitFor(client -> crystalNear(client, at) != null && client.player.onGround(), 100);
        String id = context.computeOnClient(client -> crystalNear(client, at).getUUID().toString());
        JsonObject params = new JsonObject();
        params.addProperty("target_id", id);
        params.addProperty("weapon", "bow");
        params.addProperty("max_range", 40);
        JsonObject refused = body.command("rangedAttack", params, 300);
        check("no_clear_shot".equals(refused.get("reason").getAsString()) && refused.has("clear_shot_from"),
            "from under the roof the shot was not refused with a place to shoot from: " + refused);
        JsonArray from = refused.getAsJsonArray("clear_shot_from");
        server.runCommand("tp @p " + from.get(0).getAsInt() + ".5 " + from.get(1).getAsInt() + " " + from.get(2).getAsInt() + ".5");
        context.waitFor(client -> client.player.onGround(), 60);
        JsonObject shot = body.command("rangedAttack", params, 300);
        context.waitFor(client -> crystalNear(client, at) == null, 100);
        boolean gone = context.computeOnClient(client -> crystalNear(client, at) == null);
        server.runCommand(fill(px - 2, Y, pz - 2, px + 2, Y + 3, pz + 2, "air"));
        check(gone, "shot from " + from + " the crystal stood: " + shot);
        System.out.println("MINEBOT_END PASS clearShotSpot from=" + from + " walk=" + refused.get("clear_shot_walk"));
    }

    /** Route 2: the melee target is a dragon entity whose reachable part is not its centre. */
    private static void meleePerchedDragon(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:diamond_sword");
        int px = X + 3, pz = Z + 4;
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        server.runCommand(fill(px + 1, Y, pz - 1, px + 3, Y, pz + 1, "bedrock"));
        server.runCommand("setblock " + (px + 2) + " " + Y + " " + pz + " minecraft:end_portal");
        server.runCommand("summon minecraft:ender_dragon " + (px + 2.5) + " " + (Y + 1) + " " + pz
            + " {NoAI:1b,Health:10.0f}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).isEmpty(), 200);
        JsonObject dragon = null;
        for (var value : body.state().getAsJsonArray("entities")) {
            JsonObject candidate = value.getAsJsonObject();
            if ("ender_dragon".equals(candidate.get("type").getAsString())) dragon = candidate;
        }
        check(dragon != null && dragon.get("health").getAsDouble() > 0.0, "dragon was not observed: " + dragon);
        double before = dragon.get("health").getAsDouble();
        JsonObject params = new JsonObject();
        params.addProperty("target_uuid", dragon.get("id").getAsString());
        params.addProperty("attack_range", 4.5);
        params.addProperty("cooldown_ticks", 10);
        params.addProperty("timeout_ticks", 240);
        JsonObject terminal = body.command("engageEntity", params, 400);
        double after = server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.boss.enderdragon.EnderDragon.class,
            new net.minecraft.world.phys.AABB(X, Y, Z, X + 16, Y + 16, Z + 16)).stream()
                .findFirst().map(net.minecraft.world.entity.boss.enderdragon.EnderDragon::getHealth).orElse(0.0f));
        check(after < before, "engageEntity did not reach a dragon part: before " + before + " after " + after
            + " terminal " + terminal);
        System.out.println("MINEBOT_END PASS meleePerchedDragon health_before=" + before + " health_after=" + after);
    }

    /** Arrows at pillar crystals 22-38 blocks away, aimed
     * straight at them, hit none. Aimed with the arrow's drop, one arrow per
     * action hits a crystal on a pillar 20 up and 30 away, and one 8 up and 40
     * away. Shot from beside a pillar, the arrow strikes it and the result says
     * where (the "missed" fact). */
    private static void bowHitsPillarCrystals(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:bow");
        server.runCommand("give @p minecraft:arrow 16");
        // On the arena floor: "-6.5" would be block -7, off its edge.
        int px = X - 4, pz = Z + 4;
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "arrow") == 16, 200);
        int[][] crystals = {{px + 30, Y + 20, pz}, {px + 38, Y + 8, pz + 12}};
        try {
            for (int[] at : crystals) {
                server.runCommand(fill(at[0] - 1, Y, at[2] - 1, at[0] + 1, at[1] - 2, at[2] + 1, "obsidian"));
                server.runCommand("setblock " + at[0] + " " + (at[1] - 1) + " " + at[2] + " minecraft:bedrock");
                server.runCommand("summon minecraft:end_crystal " + at[0] + ".5 " + at[1] + " " + at[2] + ".5 {ShowBottom:0b}");
                context.waitFor(client -> crystalNear(client, at) != null, 100);
                String id = context.computeOnClient(client -> crystalNear(client, at).getUUID().toString());
                JsonObject params = new JsonObject();
                params.addProperty("target_id", id);
                params.addProperty("weapon", "bow");
                params.addProperty("max_range", 64);
                JsonObject terminal = body.command("rangedAttack", params, 300);
                JsonObject shot = awaitShot(context, body, 120);
                boolean gone = context.computeOnClient(client -> crystalNear(client, at) == null);
                check(gone && terminal.get("shots").getAsInt() == 1 && "hit".equals(shot.get("outcome").getAsString()),
                    "one arrow at the crystal " + java.util.Arrays.toString(at)
                    + " ended " + terminal.get("status") + " " + terminal.get("reason") + " shots " + terminal.get("shots")
                    + " last_shot " + shot + " pitch " + terminal.get("pitch"));
            }
            // A block beside the Bot in the way: no arrow is loosed; the result
            // names the block.
            // A wall of bars beside the Bot and a roof of them over it: no
            // arrow, flat or lobbed, leaves this corner.
            server.runCommand(fill(px + 1, Y + 1, pz - 1, px + 1, Y + 3, pz + 1, "iron_bars"));
            server.runCommand(fill(px - 1, Y + 3, pz - 1, px + 1, Y + 3, pz + 1, "iron_bars"));
            int[] far = {px + 20, Y + 2, pz};
            server.runCommand("summon minecraft:end_crystal " + far[0] + ".5 " + far[1] + " " + far[2] + ".5 {ShowBottom:0b}");
            context.waitFor(client -> crystalNear(client, far) != null, 100);
            JsonObject wall = new JsonObject();
            String wallId = context.computeOnClient(client -> crystalNear(client, far).getUUID().toString());
            wall.addProperty("target_id", wallId);
            wall.addProperty("weapon", "bow");
            wall.addProperty("max_range", 64);
            JsonObject walled = body.command("rangedAttack", wall, 300);
            check("no_clear_shot".equals(walled.get("reason").getAsString()) && walled.has("shot_blocked_at")
                && walled.getAsJsonArray("shot_blocked_at").get(0).getAsInt() == px + 1,
                "a shot into the bars beside the Bot ended " + walled);
            // With a pickaxe at hand the Body breaks the bars in its reach and
            // shoots through the gap, as a player clears a caged crystal.
            server.runCommand("give @p minecraft:diamond_pickaxe");
            context.waitFor(client -> countItem(client, "diamond_pickaxe") == 1, 100);
            JsonObject through = body.command("rangedAttack", wall, 400);
            JsonObject throughShot = awaitShot(context, body, 120);
            boolean farGone = context.computeOnClient(client -> crystalNear(client, far) == null);
            check(farGone && through.has("blocks_broken_in_way") && through.get("shots").getAsInt() == 1,
                "with a pickaxe the bars in the way were not broken and shot through: " + through + " last_shot " + throughShot);
            System.out.println("MINEBOT_RANGED PASS bowHitsPillarCrystals; beside: " + walled.get("shot_blocked_at")
                + " clear from " + walled.get("clear_shot_from") + " blocks_broken_in_way " + through.get("blocks_broken_in_way"));
        } finally {
            server.runCommand("kill @e[type=end_crystal]");
            server.runCommand(fill(px, Y, pz - 2, px + 40, Y + 20, pz + 14, "air"));
            arena(server);
        }
    }

    /** A target moving across the line of sight needs the lead supplied by the
     * Body; the same target with the test-only lead flag off should miss. */
    private static void leadHitsMovingTarget(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:bow");
        server.runCommand("give @p minecraft:arrow 24");
        int px = X - 4, pz = Z + 4;
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "arrow") == 24, 200);
        int leadHits = 0;
        int plainHits = 0;
        final int shots = 3;
        try {
            for (int shot = 0; shot < shots; shot++) {
                String plainId = movingTarget(context, server, px, pz);
                JsonObject plain = new JsonObject();
                plain.addProperty("target_id", plainId);
                plain.addProperty("weapon", "bow");
                plain.addProperty("max_range", 64);
                plain.addProperty("lead", false); // comparison control used only by this GameTest
                JsonObject withoutLead = body.command("rangedAttack", plain, 300);
                JsonObject plainShot = awaitShot(context, body, 120);
                withoutLead.add("last_shot", plainShot);
                if (!"missed".equals(plainShot.get("outcome").getAsString())) plainHits++;
                check(withoutLead.has("lead_blocks") && withoutLead.get("lead_blocks").getAsDouble() < 0.01,
                    "lead-off shot did not report zero lead: " + withoutLead);
                server.runCommand("kill @e[tag=lead]");
                server.runCommand("kill @e[type=minecraft:arrow]");

                String leadId = movingTarget(context, server, px, pz);
                JsonObject aimed = new JsonObject();
                aimed.addProperty("target_id", leadId);
                aimed.addProperty("weapon", "bow");
                aimed.addProperty("max_range", 64);
                JsonObject withLead = body.command("rangedAttack", aimed, 300);
                JsonObject leadShot = awaitShot(context, body, 120);
                withLead.add("last_shot", leadShot);
                if (!"missed".equals(leadShot.get("outcome").getAsString())) leadHits++;
                System.out.println("MINEBOT_LEAD shot=" + shot + " off=" + shotSummary(withoutLead) + " on=" + shotSummary(withLead));
                check(withLead.has("lead_blocks") && withLead.get("lead_blocks").getAsDouble() > 0.1
                        && withLead.has("predicted_target_pos"),
                    "moving-target shot reported no lead: " + withLead);
                server.runCommand("kill @e[tag=lead]");
                server.runCommand("kill @e[type=minecraft:arrow]");
            }
            check(plainHits == 0 && leadHits >= 2,
                "moving-target comparison: lead hits " + leadHits + "/" + shots + ", lead-off hits " + plainHits + "/" + shots);
            System.out.println("MINEBOT_RANGED PASS leadHitsMovingTarget lead_hits=" + leadHits + "/" + shots
                + " lead_off_hits=" + plainHits + "/" + shots);
        } finally {
            server.runCommand("setblock " + (px + 30) + " " + (Y - 4) + " " + (pz - 12) + " minecraft:air");
            server.runCommand("kill @e[tag=lead]");
            server.runCommand("kill @e[type=minecraft:arrow]");
            arena(server);
        }
    }

    /** The outcome of the last arrow, as the Body follows it after the shot ended (last_shot). */
    private static JsonObject awaitShot(ClientGameTestContext context, BodyIpc body, int ticks) {
        JsonObject shot = null;
        for (int tick = 0; tick <= ticks; tick += 2) {
            JsonObject state = body.state();
            shot = state.has("last_shot") ? state.getAsJsonObject("last_shot") : null;
            if (shot != null && !"in_flight".equals(shot.get("outcome").getAsString())) return shot;
            context.waitTicks(2);
        }
        throw new AssertionError("the last shot never resolved: " + shot);
    }

    /** Release ends the shot. A later last_shot update reports the impact
     * against a crystal or a golem. */
    private static void rangedEndsAtRelease(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:bow");
        server.runCommand("give @p minecraft:arrow 8");
        int px = X - 4, pz = Z + 4;
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "arrow") == 8, 200);
        StringBuilder summary = new StringBuilder();
        try {
            int[] at = {px + 16, Y + 1, pz};
            server.runCommand("setblock " + at[0] + " " + Y + " " + at[2] + " minecraft:bedrock");
            server.runCommand("summon minecraft:end_crystal " + at[0] + ".5 " + at[1] + " " + at[2] + ".5 {ShowBottom:0b}");
            context.waitFor(client -> crystalNear(client, at) != null, 100);
            String crystal = context.computeOnClient(client -> crystalNear(client, at).getUUID().toString());
            server.runCommand("summon minecraft:iron_golem " + (px + 12) + ".5 " + Y + " " + (pz + 6) + ".5 {NoAI:1b,Silent:1b,Tags:[\"shot\"]}");
            context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(32),
                entity -> entity.getType() == net.minecraft.world.entity.EntityType.IRON_GOLEM).isEmpty(), 100);
            String golem = context.computeOnClient(client -> client.level.getEntities(client.player,
                client.player.getBoundingBox().inflate(32), entity -> entity.getType() == net.minecraft.world.entity.EntityType.IRON_GOLEM)
                .stream().findFirst().orElseThrow().getUUID().toString());
            for (String id : new String[] {crystal, golem}) {
                JsonObject params = new JsonObject();
                params.addProperty("target_id", id);
                params.addProperty("weapon", "bow");
                params.addProperty("max_range", 64);
                int[] tick = {0};
                int[] lastDrawn = {-1};
                JsonObject terminal = body.terminal(body.startCommand("rangedAttack", params, 300), 340, () -> {
                    if (context.computeOnClient(client -> client.player.isUsingItem())) lastDrawn[0] = tick[0];
                    tick[0]++;
                });
                int afterRelease = tick[0] - lastDrawn[0];
                JsonObject shot = awaitShot(context, body, 120);
                summary.append(id.equals(crystal) ? "crystal" : "golem").append(": ").append(terminal.get("reason"))
                    .append(" ").append(afterRelease).append(" ticks after release, last_shot ").append(shot).append("; ");
                check("completed".equals(terminal.get("status").getAsString()) && "arrow_released".equals(terminal.get("reason").getAsString())
                    && terminal.get("shots").getAsInt() == 1, "the shot ended " + terminal.get("status") + " " + terminal.get("reason"));
                check(lastDrawn[0] >= 0 && afterRelease <= 10, "the action ended " + afterRelease + " ticks after the release");
                check(!"missed".equals(shot.get("outcome").getAsString()), "the arrow missed: " + shot);
            }
            System.out.println("MINEBOT_RANGED PASS rangedEndsAtRelease " + summary);
        } finally {
            server.runCommand("kill @e[type=end_crystal]");
            server.runCommand("kill @e[type=iron_golem]");
            server.runCommand("kill @e[type=minecraft:arrow]");
            arena(server);
        }
    }

    /** A living target beyond max_range is not walked to: the action fails
     * out_of_range with the distance and the Body stays where it stood. */
    private static void rangedOutOfRangeHonest(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:bow");
        server.runCommand("give @p minecraft:arrow 8");
        int px = X - 4, pz = Z + 4;
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "arrow") == 8, 200);
        try {
            server.runCommand(fill(px + 1, Y - 1, pz - 1, px + 40, Y - 1, pz + 1, "stone"));
            server.runCommand("summon minecraft:iron_golem " + (px + 36) + ".5 " + Y + " " + pz + ".5 {NoAI:1b,Silent:1b}");
            context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(48),
                entity -> entity.getType() == net.minecraft.world.entity.EntityType.IRON_GOLEM).isEmpty(), 100);
            String golem = context.computeOnClient(client -> client.level.getEntities(client.player,
                client.player.getBoundingBox().inflate(48), entity -> entity.getType() == net.minecraft.world.entity.EntityType.IRON_GOLEM)
                .stream().findFirst().orElseThrow().getUUID().toString());
            double[] start = context.computeOnClient(client -> new double[] {client.player.getX(), client.player.getZ()});
            JsonObject params = new JsonObject();
            params.addProperty("target_id", golem);
            params.addProperty("weapon", "bow");
            params.addProperty("max_range", 24);
            double[] farthest = {0.0};
            JsonObject terminal = body.terminal(body.startCommand("rangedAttack", params, 300), 340, () -> {
                double moved = context.computeOnClient(client -> Math.hypot(client.player.getX() - start[0], client.player.getZ() - start[1]));
                farthest[0] = Math.max(farthest[0], moved);
            });
            String summary = "status=" + terminal.get("status") + " reason=" + terminal.get("reason") + " target_distance="
                + terminal.get("target_distance") + " max_range=" + terminal.get("max_range") + " shots=" + terminal.get("shots")
                + " moved=" + farthest[0];
            check("failed".equals(terminal.get("status").getAsString()) && "out_of_range".equals(terminal.get("reason").getAsString())
                && terminal.has("target_distance") && terminal.get("target_distance").getAsDouble() > 24.0
                && terminal.get("shots").getAsInt() == 0 && farthest[0] < 0.3, "an out-of-range golem: " + summary);
            System.out.println("MINEBOT_RANGED PASS rangedOutOfRangeHonest " + summary);
        } finally {
            server.runCommand("kill @e[type=iron_golem]");
            server.runCommand(fill(px + 1, Y - 1, pz - 1, px + 40, Y - 1, pz + 1, "air"));
            arena(server);
        }
    }

    // keep_moving cases: a floating platform 26 by 26, centred on (KX, KZ), feet at KY.
    private static final int KX = 114, KY = 160, KZ = 0;

    private static void keepMovingPlatform(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("forceload add " + (KX - 24) + " " + (KZ - 24) + " " + (KX + 24) + " " + (KZ + 24));
        server.runCommand(fill(KX - 16, KY - 1, KZ - 16, KX + 16, KY + 4, KZ + 16, "air"));
        server.runCommand(fill(KX - 13, KY - 1, KZ - 13, KX + 12, KY - 1, KZ + 12, "stone"));
        server.runCommand("tp @p " + KX + ".5 " + KY + " " + KZ + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getY() == KY
            && client.player.blockPosition().getX() == KX && client.player.blockPosition().getZ() == KZ, 300);
        context.waitTicks(20);
    }

    private static void keepMovingCleanup(TestServerContext server) {
        server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
        server.runCommand(fill(KX - 16, KY - 1, KZ - 16, KX + 16, KY + 4, KZ + 16, "air"));
        server.runCommand("forceload remove " + (KX - 24) + " " + (KZ - 24) + " " + (KX + 24) + " " + (KZ + 24));
        server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
    }

    /** keep_moving: a minute
     * sprinting about a platform over the void, radius 12 reaching past its
     * edges, with a harming cloud and a magma patch inside. Sampled every tick
     * on the server: the Body never falls, never stands still for more than
     * a second, visits many points, is in the cloud or on magma at most a
     * moment, and stops at once when cancelled. */
    private static void keepMovingStaysSafe(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("clear @p");
        server.runCommand("effect clear @p");
        keepMovingPlatform(context, server);
        int cloudX = KX - 5, cloudZ = KZ - 4;
        int magmaX = KX + 5, magmaZ = KZ + 5;
        try {
            server.runCommand(fill(magmaX - 1, KY - 1, magmaZ - 1, magmaX + 1, KY - 1, magmaZ + 1, "magma_block"));
            server.runCommand("summon minecraft:area_effect_cloud " + cloudX + ".5 " + KY + " " + cloudZ + ".5"
                + " {Radius:3.0f,RadiusPerTick:0.0f,Duration:6000,WaitTime:0,ReapplicationDelay:20,potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
            server.runCommand("effect give @p minecraft:regeneration infinite 1 true");
            context.waitFor(client -> !client.level.getEntitiesOfClass(net.minecraft.world.entity.AreaEffectCloud.class,
                client.player.getBoundingBox().inflate(16)).isEmpty(), 100);
            JsonObject params = new JsonObject();
            params.addProperty("radius", 12);
            params.addProperty("sprint", true);
            String id = body.startCommand("keepMoving", params, 1600);
            final int ticks = 1200;
            double lowest = Double.MAX_VALUE;
            int still = 0, longestStill = 0, inCloud = 0, longestCloud = 0, cloudTicks = 0, onMagma = 0, longestMagma = 0;
            int sprintTicks = 0;
            double travelled = 0.0;
            java.util.Set<String> cells = new java.util.HashSet<>();
            double[] last = null;
            for (int tick = 0; tick < ticks; tick++) {
                context.waitTick();
                double[] at = server.computeOnServer(s -> {
                    var player = s.getPlayerList().getPlayers().get(0);
                    return new double[] {player.getX(), player.getY(), player.getZ(), player.isSprinting() ? 1 : 0,
                        s.overworld().getBlockState(player.getOnPos()).is(net.minecraft.world.level.block.Blocks.MAGMA_BLOCK) ? 1 : 0};
                });
                check(body.terminalIfAny(id) == null, "keepMoving ended by itself at tick " + tick);
                lowest = Math.min(lowest, at[1]);
                if (last != null) {
                    double step = Math.hypot(at[0] - last[0], at[2] - last[2]);
                    travelled += step;
                    still = step < 0.02 ? still + 1 : 0;
                    longestStill = Math.max(longestStill, still);
                }
                last = at;
                if (at[3] > 0) sprintTicks++;
                cells.add(Math.floorDiv((int) Math.floor(at[0]), 2) + "," + Math.floorDiv((int) Math.floor(at[2]), 2));
                boolean cloud = Math.hypot(at[0] - (cloudX + 0.5), at[2] - (cloudZ + 0.5)) <= 3.0;
                inCloud = cloud ? inCloud + 1 : 0;
                if (cloud) cloudTicks++;
                longestCloud = Math.max(longestCloud, inCloud);
                onMagma = at[4] > 0 ? onMagma + 1 : 0;
                longestMagma = Math.max(longestMagma, onMagma);
            }
            body.cancel(id);
            int[] stopTicks = {0};
            JsonObject terminal = body.terminal(id, 100, () -> stopTicks[0]++);
            JsonObject moving = terminal.has("keep_moving") ? terminal.getAsJsonObject("keep_moving") : new JsonObject();
            int visited = moving.has("points_visited") ? moving.get("points_visited").getAsInt() : -1;
            float health = context.computeOnClient(client -> client.player.getHealth());
            String summary = "ticks=" + ticks + " travelled=" + Math.round(travelled) + " points_visited=" + visited
                + " cells2x2=" + cells.size() + " longest_still_ticks=" + longestStill + " lowest_y=" + lowest
                + " cloud_ticks=" + cloudTicks + " longest_in_cloud=" + longestCloud + " longest_on_magma=" + longestMagma
                + " sprint_ticks=" + sprintTicks + " health=" + health + " stop=" + terminal.get("status") + "/"
                + terminal.get("reason") + " in " + stopTicks[0] + " ticks; keep_moving=" + moving;
            System.out.println("MINEBOT_KEEP keepMovingStaysSafe " + summary);
            check(lowest >= KY - 0.6, "the Body fell: " + summary);
            check(longestStill <= 20, "the Body stood still too long: " + summary);
            check(visited >= 15 && cells.size() >= 30, "too few points: " + summary);
            check(longestCloud <= 20 && longestMagma <= 10, "the Body stayed in the damage: " + summary);
            check(sprintTicks >= ticks / 3, "the Body hardly sprinted: " + summary);
            check("canceled".equals(terminal.get("status").getAsString()) && stopTicks[0] <= 10, "the cancel was not prompt: " + summary);
            System.out.println("MINEBOT_KEEP PASS keepMovingStaysSafe " + summary);
        } finally {
            server.runCommand("effect clear @p");
            keepMovingCleanup(server);
        }
    }

    // Legs, hands, eyes: the leg mode is held by the Body,
    // installed under a commit as Python sends it (control authority 1b).
    private static int legCommits;

    private static JsonObject movement(String mode, int radius) {
        JsonObject params = new JsonObject();
        params.addProperty("mode", mode);
        if (mode.equals("keep_moving")) {
            params.addProperty("radius", radius);
            params.addProperty("sprint", true);
        }
        String id = "gametest-legs-" + (++legCommits);
        params.add("commit", legCommit(id, "install", id, -1));
        return params;
    }

    /** A leg commit: an install names its own setting; a resume names the setting and the pause it ends. */
    private static JsonObject legCommit(String commitId, String op, String setting, int pause) {
        JsonObject commit = new JsonObject();
        commit.addProperty("commit_id", commitId);
        commit.addProperty("op", op);
        commit.addProperty("setting", setting);
        if (pause >= 0) commit.addProperty("pause", pause);
        commit.add("scope", com.google.gson.JsonNull.INSTANCE);
        commit.addProperty("policy_rev", 0);
        return commit;
    }

    /** True while the client presses any movement key or Baritone paths. */
    private static boolean legsInput(ClientGameTestContext context) {
        return context.computeOnClient(client -> client.options.keyUp.isDown() || client.options.keyDown.isDown()
            || client.options.keyLeft.isDown() || client.options.keyRight.isDown()
            || baritone.api.BaritoneAPI.getProvider().getPrimaryBaritone().getPathingBehavior().isPathing());
    }

    private static JsonObject gaze(boolean down) {
        JsonObject params = new JsonObject();
        params.addProperty("look_down", down);
        return params;
    }

    /** The Agent's eyes setting: kept off the faces a look angers. */
    private static JsonObject offFaces(boolean on) {
        JsonObject params = new JsonObject();
        params.addProperty("off_faces", on);
        return params;
    }

    private static String golemId(ClientGameTestContext context) {
        return context.computeOnClient(client -> client.level.getEntitiesOfClass(
            net.minecraft.world.entity.animal.golem.IronGolem.class, client.player.getBoundingBox().inflate(48))
            .stream().findFirst().orElseThrow().getUUID().toString());
    }

    private static float golemHealth(TestServerContext server) {
        return server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.animal.golem.IronGolem.class, new net.minecraft.world.phys.AABB(-200, 0, -200, 300, 300, 300))
            .stream().findFirst().map(g -> g.getHealth()).orElse(-1.0f));
    }

    /** Server positions, tick by tick: the longest run of ticks the Body stood still. */
    private static final class Stillness implements Runnable {
        final TestServerContext server;
        double[] last;
        int still, longest, ticks;
        double travelled;
        Stillness(TestServerContext server) { this.server = server; }
        public void run() {
            double[] at = serverPlayer(server);
            if (last != null) {
                double step = Math.hypot(at[0] - last[0], at[2] - last[2]);
                travelled += step;
                still = step < 0.02 ? still + 1 : 0;
                longest = Math.max(longest, still);
            }
            last = at;
            ticks++;
        }
        void waitTicks(ClientGameTestContext context, int n) {
            for (int i = 0; i < n; i++) { context.waitTick(); run(); }
        }
        public String toString() {
            return "ticks=" + ticks + " travelled=" + Math.round(travelled) + " longest_still=" + longest;
        }
    }

    /** Keep moving, four shots at a golem and one eat: the legs never stop, every shot flies true. */
    private static void legsKeepGoingThroughHands(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty easy");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("clear @p");
        server.runCommand("effect clear @p");
        keepMovingPlatform(context, server);
        int gx = KX, gz = KZ + 18;
        try {
            server.runCommand(fill(gx - 1, KY - 1, gz - 1, gx + 1, KY - 1, gz + 1, "stone"));
            server.runCommand("summon minecraft:iron_golem " + gx + ".5 " + KY + " " + gz + ".5 {NoAI:1b,Silent:1b}");
            server.runCommand("give @p minecraft:bow");
            server.runCommand("give @p minecraft:arrow 32");
            server.runCommand("give @p minecraft:cooked_beef 8");
            server.runCommand("effect give @p minecraft:resistance infinite 4 true");
            context.waitFor(client -> countItem(client, "cooked_beef") == 8 && !client.level.getEntitiesOfClass(
                net.minecraft.world.entity.animal.golem.IronGolem.class, client.player.getBoundingBox().inflate(40)).isEmpty(), 200);
            String golem = golemId(context);
            float before = golemHealth(server);
            JsonObject set = body.command("setMovement", movement("keep_moving", 10), 40);
            check("movement_set".equals(set.get("reason").getAsString()), "setMovement: " + set);
            Stillness legs = new Stillness(server);
            legs.waitTicks(context, 60);
            StringBuilder shots = new StringBuilder();
            for (int i = 0; i < 4; i++) {
                JsonObject params = new JsonObject();
                params.addProperty("target_id", golem);
                params.addProperty("weapon", "bow");
                params.addProperty("max_range", 64);
                JsonObject shot = body.terminal(body.startCommand("rangedAttack", params, 300), 340, legs);
                shots.append(shot.get("reason").getAsString()).append(' ');
                check("arrow_released".equals(shot.get("reason").getAsString()), "shot " + i + ": " + shot.get("reason") + " " + legs);
                legs.waitTicks(context, 25);
            }
            server.runOnServer(s -> s.getPlayerList().getPlayers().get(0).getFoodData().setFoodLevel(10));
            legs.waitTicks(context, 5);
            JsonObject eat = new JsonObject();
            eat.addProperty("item", "cooked_beef");
            eat.addProperty("mode", "continuous");
            eat.addProperty("ticks", 80);
            JsonObject ate = body.terminal(body.startCommand("useItem", eat, 200), 240, legs);
            legs.waitTicks(context, 20);
            float after = golemHealth(server);
            JsonObject state = body.state();
            String summary = legs + " shots=" + shots + "golem " + before + "->" + after + " eat=" + ate.get("reason")
                + " movement=" + state.get("movement");
            System.out.println("MINEBOT_LEGS legsKeepGoingThroughHands " + summary);
            check(legs.longest <= 20, "the legs stopped: " + summary);
            check(after <= before - 18.0f, "fewer than three hits: " + summary);
            check("item_consumed".equals(ate.get("reason").getAsString()), "not eaten: " + summary);
            check("keep_moving".equals(state.getAsJsonObject("movement").get("mode").getAsString()), "the mode ended: " + summary);
            System.out.println("MINEBOT_LEGS PASS legsKeepGoingThroughHands " + summary);
        } finally {
            body.command("setMovement", movement("stand", 0), 40);
            server.runCommand("effect clear @p");
            server.runCommand("kill @e[type=iron_golem]");
            server.runCommand("kill @e[type=minecraft:arrow]");
            server.runCommand(fill(gx - 1, KY - 1, gz - 1, gx + 1, KY - 1, gz + 1, "air"));
            server.runCommand("difficulty peaceful");
            keepMovingCleanup(server);
        }
    }

    /**
     * A leg action (a walk) holds the legs; when it ends the setting is kept but the legs stay paused and
     * ask once. A grant for another pause is refused; the matching resume commit walks them, once.
     */
    private static void legsResumeAfterLegAction(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        keepMovingPlatform(context, server);
        try {
            JsonObject set = movement("keep_moving", 10);
            String setting = set.getAsJsonObject("commit").get("setting").getAsString();
            body.command("setMovement", set, 40);
            Stillness legs = new Stillness(server);
            legs.waitTicks(context, 40);
            String walk = body.startObjective("near:" + (KX + 6) + ":" + KY + ":" + (KZ + 6) + ":1", 300);
            boolean[] held = {false};
            JsonObject walked = body.terminal(walk, 340, () -> {
                JsonObject movement = body.state().getAsJsonObject("movement");
                if (movement.has("held_by_action") && movement.get("held_by_action").getAsBoolean()) held[0] = true;
            });
            JsonObject asked = body.bodyEvent("legs_resume_wanted", 20, () -> {}).getAsJsonObject("data");
            int pause = asked.get("pause").getAsInt();
            Stillness waiting = new Stillness(server);
            boolean[] input = {false};
            for (int i = 0; i < 40; i++) {
                waiting.waitTicks(context, 1);
                input[0] |= legsInput(context);
            }
            JsonObject stale = body.command("resumeLegs", legCommit("gametest-resume-stale", "resume", setting, pause - 1), 40);
            Stillness after = new Stillness(server);
            JsonObject granted = body.command("resumeLegs", legCommit("gametest-resume-1", "resume", setting, pause), 40);
            after.waitTicks(context, 60);
            JsonObject replay = body.command("resumeLegs", legCommit("gametest-resume-1", "resume", setting, pause), 40);
            JsonObject movement = body.state().getAsJsonObject("movement");
            String summary = "walk=" + walked.get("status") + "/" + walked.get("reason") + " held_during_walk=" + held[0]
                + " asked=" + asked + " waiting: " + waiting + " input_while_paused=" + input[0]
                + " stale=" + stale.get("reason") + " granted=" + granted.get("reason") + " replay=" + replay.get("reason")
                + " after: " + after + " movement=" + movement;
            System.out.println("MINEBOT_LEGS legsResumeAfterLegAction " + summary);
            check("completed".equals(walked.get("status").getAsString()), "the walk failed: " + summary);
            check(held[0], "the walk did not hold the legs: " + summary);
            check(setting.equals(asked.get("setting").getAsString()), "asked for another setting: " + summary);
            check(waiting.travelled < 0.5 && !input[0], "the legs walked before a grant: " + summary);
            check("legs_resume_refused:old_pause".equals(stale.get("reason").getAsString()), "a stale grant was taken: " + summary);
            check("legs_resume_granted".equals(granted.get("reason").getAsString()), "the grant was refused: " + summary);
            check("legs_resume_refused:replayed".equals(replay.get("reason").getAsString()), "a replay was taken: " + summary);
            check(after.travelled >= 3.0 && after.longest <= 20, "the legs did not go on: " + summary);
            check("keep_moving".equals(movement.get("mode").getAsString()) && !movement.get("held_by_action").getAsBoolean(),
                "the mode is not back: " + summary);
            System.out.println("MINEBOT_LEGS PASS legsResumeAfterLegAction " + summary);
        } finally {
            body.command("setMovement", movement("stand", 0), 40);
            keepMovingCleanup(server);
        }
    }

    /** Stand while a leg action holds the legs: after the action nothing asks, nothing walks, no key is down. */
    private static void legsStandReplacesPausedLegs(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        keepMovingPlatform(context, server);
        try {
            body.command("setMovement", movement("keep_moving", 10), 40);
            context.waitTicks(40);
            String walk = body.startObjective("near:" + (KX - 6) + ":" + KY + ":" + (KZ - 6) + ":1", 300);
            context.waitTicks(5);
            JsonObject stood = body.command("setMovement", movement("stand", 0), 40);
            JsonObject walked = body.terminal(walk, 340, () -> {});
            Stillness after = new Stillness(server);
            boolean[] input = {false};
            for (int i = 0; i < 60; i++) {
                after.waitTicks(context, 1);
                input[0] |= legsInput(context);
            }
            boolean asked;
            try {
                body.bodyEvent("legs_resume_wanted", 1, () -> {});
                asked = true;
            } catch (AssertionError none) {
                asked = false;
            }
            JsonObject movement = body.state().getAsJsonObject("movement");
            String summary = "stood=" + stood.get("reason") + " walk=" + walked.get("status") + "/" + walked.get("reason")
                + " after: " + after + " input=" + input[0] + " movement=" + movement;
            System.out.println("MINEBOT_LEGS legsStandReplacesPausedLegs " + summary);
            check("movement_set".equals(stood.get("reason").getAsString()), "stand was refused: " + summary);
            check("stand".equals(movement.get("mode").getAsString()), "a mode is left: " + summary);
            check(after.travelled < 0.5 && !input[0], "old leg input after stand: " + summary);
            check(!asked, "a stood setting asked to resume: " + summary);
            System.out.println("MINEBOT_LEGS PASS legsStandReplacesPausedLegs " + summary);
        } finally {
            body.command("setMovement", movement("stand", 0), 40);
            keepMovingCleanup(server);
        }
    }

    /** Walled in by bedrock, the mode ends by itself and says where and why; it never stands silently. */
    private static void legsEndWhenWalledIn(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        keepMovingPlatform(context, server);
        try {
            server.runCommand(fill(KX - 1, KY, KZ - 1, KX + 1, KY + 2, KZ + 1, "bedrock"));
            server.runCommand(fill(KX, KY, KZ, KX, KY + 1, KZ, "air"));
            context.waitTicks(10);
            body.command("setMovement", movement("keep_moving", 10), 40);
            int[] ticks = {0};
            JsonObject ended = body.bodyEvent("movement_ended", 600, () -> ticks[0]++);
            JsonObject data = ended.getAsJsonObject("data");
            JsonObject movement = body.state().getAsJsonObject("movement");
            String summary = "after " + ticks[0] + " ticks reason=" + data.get("reason") + " position=" + data.get("position")
                + " movement=" + movement;
            System.out.println("MINEBOT_LEGS legsEndWhenWalledIn " + summary);
            check(data.has("reason") && data.has("position"), "no reason or position: " + summary);
            check("stand".equals(movement.get("mode").getAsString()), "still a mode: " + summary);
            System.out.println("MINEBOT_LEGS PASS legsEndWhenWalledIn " + summary);
        } finally {
            body.command("setMovement", movement("stand", 0), 40);
            server.runCommand(fill(KX - 1, KY, KZ - 1, KX + 1, KY + 2, KZ + 1, "air"));
            keepMovingCleanup(server);
        }
    }

    /** The look-down setting holds while standing; a shot aims and the eyes go back down. */
    private static void gazeHoldsStanding(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:bow");
        server.runCommand("give @p minecraft:arrow 8");
        int px = X - 4, pz = Z + 4;
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5 0 0");
        context.waitFor(client -> client.player.onGround() && countItem(client, "arrow") == 8, 200);
        try {
            server.runCommand("summon minecraft:iron_golem " + (px + 12) + ".5 " + Y + " " + pz + ".5 {NoAI:1b,Silent:1b}");
            context.waitFor(client -> !client.level.getEntitiesOfClass(net.minecraft.world.entity.animal.golem.IronGolem.class,
                client.player.getBoundingBox().inflate(32)).isEmpty(), 100);
            String golem = golemId(context);
            body.command("setGaze", gaze(true), 40);
            float lowestIdle = 90.0f;
            for (int i = 0; i < 40; i++) {
                context.waitTick();
                if (i >= 2) lowestIdle = Math.min(lowestIdle, context.computeOnClient(client -> client.player.getXRot()));
            }
            JsonObject params = new JsonObject();
            params.addProperty("target_id", golem);
            params.addProperty("weapon", "bow");
            params.addProperty("max_range", 64);
            float[] aimed = {90.0f};
            JsonObject shot = body.terminal(body.startCommand("rangedAttack", params, 300), 340,
                () -> aimed[0] = Math.min(aimed[0], context.computeOnClient(client -> client.player.getXRot())));
            int back = -1;
            for (int i = 0; i < 20 && back < 0; i++) {
                context.waitTick();
                if (context.computeOnClient(client -> client.player.getXRot()) >= 60.0f) back = i;
            }
            JsonObject state = body.state();
            String summary = "idle_lowest_pitch=" + lowestIdle + " aimed_pitch=" + aimed[0] + " shot=" + shot.get("reason")
                + " back_down_after=" + back + " gaze_look_down=" + state.get("gaze_look_down");
            System.out.println("MINEBOT_LEGS gazeHoldsStanding " + summary);
            check(lowestIdle >= 60.0f, "standing did not look down: " + summary);
            check(aimed[0] < 30.0f, "the shot did not aim: " + summary);
            check(back >= 0 && back <= 10, "the eyes did not go back down: " + summary);
            check(state.get("gaze_look_down").getAsBoolean(), "the setting is gone: " + summary);
            System.out.println("MINEBOT_LEGS PASS gazeHoldsStanding " + summary);
        } finally {
            body.command("setGaze", gaze(false), 40);
            server.runCommand("kill @e[type=iron_golem]");
            server.runCommand("kill @e[type=minecraft:arrow]");
            arena(server);
        }
    }

    /** Death resets the legs to stand and the eyes to level, and the death facts say so. */
    private static void legsResetOnDeath(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        keepMovingPlatform(context, server);
        try {
            body.command("setMovement", movement("keep_moving", 10), 40);
            body.command("setGaze", gaze(true), 40);
            context.waitTicks(40);
            server.runCommand("kill @p");
            JsonObject death = body.bodyEvent("death", 100, () -> {}).getAsJsonObject("data");
            body.bodyEvent("respawned", 400, () -> {});
            context.waitTicks(20);
            JsonObject state = body.state();
            String summary = "movement_reset=" + death.get("movement_reset") + " gaze_reset=" + death.get("gaze_reset")
                + " movement=" + state.get("movement") + " gaze_look_down=" + state.get("gaze_look_down");
            System.out.println("MINEBOT_LEGS legsResetOnDeath " + summary);
            check(death.has("movement_reset") && death.get("movement_reset").getAsBoolean()
                && death.has("gaze_reset") && death.get("gaze_reset").getAsBoolean(), "the death facts: " + summary);
            check("stand".equals(state.getAsJsonObject("movement").get("mode").getAsString())
                && !state.get("gaze_look_down").getAsBoolean(), "not reset: " + summary);
            System.out.println("MINEBOT_LEGS PASS legsResetOnDeath " + summary);
        } finally {
            keepMovingCleanup(server);
            context.waitFor(client -> client.player.isAlive() && client.player.onGround(), 400);
        }
    }

    /** Feasibility probe: can a hand act
     * while Baritone's legs keep going? keepMoving runs; from the test the bow
     * is drawn 22 ticks and released, aimed at a golem off the platform, and
     * cooked beef is eaten. Measured on the server: the Body's speed while
     * drawing and eating, the arrow's launch yaw/pitch against the aim, the
     * golem's health, the beef count. A standing shot is the control. Prints
     * numbers; checks only that keepMoving was not ended by the hand. */
    private static void handsWhileLegsMove(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("clear @p");
        server.runCommand("effect clear @p");
        keepMovingPlatform(context, server);
        int gx = KX, gz = KZ + 18;
        try {
            server.runCommand(fill(gx - 1, KY - 1, gz - 1, gx + 1, KY - 1, gz + 1, "stone"));
            server.runCommand("summon minecraft:iron_golem " + gx + ".5 " + KY + " " + gz + ".5 {NoAI:1b,Silent:1b}");
            server.runCommand("give @p minecraft:bow");
            server.runCommand("give @p minecraft:arrow 32");
            server.runCommand("give @p minecraft:cooked_beef 8");
            server.runCommand("effect give @p minecraft:resistance infinite 4 true");
            context.waitFor(client -> countItem(client, "cooked_beef") == 8 && !client.level.getEntitiesOfClass(
                net.minecraft.world.entity.animal.golem.IronGolem.class, client.player.getBoundingBox().inflate(40)).isEmpty(), 200);
            StringBuilder out = new StringBuilder();
            out.append(probeShot(context, server, "standing")).append(" | ");
            JsonObject params = new JsonObject();
            params.addProperty("radius", 10);
            params.addProperty("sprint", true);
            String id = body.startCommand("keepMoving", params, 3000);
            context.waitTicks(60);
            for (int i = 0; i < 8; i++) {
                out.append(probeShot(context, server, (i < 2 ? "moving" : "moving_snap") + i, i >= 2)).append(" | ");
                check(body.terminalIfAny(id) == null, "keepMoving ended during the shot: " + out);
                context.waitTicks(15);
            }
            // Peaceful refills food: eat on easy, with no mob near the sky platform.
            server.runCommand("difficulty easy");
            server.runOnServer(s -> s.getPlayerList().getPlayers().get(0).getFoodData().setFoodLevel(10));
            context.waitTicks(10);
            server.runCommand("kill @e[type=!player,type=!iron_golem]");
            out.append(probeEat(context, server)).append(" | ");
            check(body.terminalIfAny(id) == null, "keepMoving ended during the eat: " + out);
            body.cancel(id);
            body.terminal(id, 100, () -> {});
            System.out.println("MINEBOT_CHANNELS PROBE handsWhileLegsMove " + out);
        } finally {
            server.runCommand("effect clear @p");
            server.runCommand("kill @e[type=iron_golem]");
            server.runCommand("kill @e[type=minecraft:arrow]");
            server.runCommand(fill(gx - 1, KY - 1, gz - 1, gx + 1, KY - 1, gz + 1, "air"));
            keepMovingCleanup(server);
        }
    }

    private static double[] serverPlayer(TestServerContext server) {
        return server.computeOnServer(s -> {
            var player = s.getPlayerList().getPlayers().get(0);
            return new double[] {player.getX(), player.getY(), player.getZ(), player.getYRot(), player.getXRot()};
        });
    }

    /** One bow draw from the test thread, aimed every tick at the golem; the legs are whatever runs. */
    private static String probeShot(ClientGameTestContext context, TestServerContext server, String label) {
        return probeShot(context, server, label, false);
    }

    private static String probeShot(ClientGameTestContext context, TestServerContext server, String label, boolean snapAtRelease) {
        float golemBefore = server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.animal.golem.IronGolem.class, new net.minecraft.world.phys.AABB(KX - 40, KY - 10, KZ - 40, KX + 40, KY + 10, KZ + 40))
            .stream().findFirst().map(g -> g.getHealth()).orElse(-1.0f));
        java.util.Set<Integer> arrowsBefore = server.computeOnServer(s -> new java.util.HashSet<>(s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.projectile.arrow.Arrow.class, new net.minecraft.world.phys.AABB(KX - 60, KY - 30, KZ - 60, KX + 60, KY + 30, KZ + 60))
            .stream().map(a -> a.getId()).toList()));
        float[] aim = new float[2];
        double moved = 0.0;
        double[] last = serverPlayer(server);
        for (int tick = 0; tick <= 22; tick++) {
            final int t = tick;
            context.runOnClient(client -> {
                var golem = client.level.getEntitiesOfClass(net.minecraft.world.entity.animal.golem.IronGolem.class,
                    client.player.getBoundingBox().inflate(48)).stream().findFirst().orElseThrow();
                double dx = golem.getX() - client.player.getX(), dz = golem.getZ() - client.player.getZ();
                double dy = golem.getY() + 1.4 - client.player.getEyeY();
                double h = Math.hypot(dx, dz);
                aim[0] = (float) (Math.atan2(dz, dx) * 180.0 / Math.PI) - 90.0f;
                aim[1] = (float) (-Math.atan2(dy, h) * 180.0 / Math.PI) - (float) (h * 0.12);
                client.player.setYRot(aim[0]);
                client.player.setXRot(aim[1]);
                if (t == 0) {
                    for (int slot = 0; slot < 9; slot++) {
                        if (client.player.getInventory().getItem(slot).is(net.minecraft.world.item.Items.BOW)) {
                            client.player.getInventory().setSelectedSlot(slot);
                        }
                    }
                    client.options.keyUse.setDown(true);
                    client.gameMode.useItem(client.player, net.minecraft.world.InteractionHand.MAIN_HAND);
                } else if (t == 22) {
                    client.options.keyUse.setDown(false);
                    if (snapAtRelease) {
                        // A player's look is its aim: the server takes the arrow's
                        // direction from the last rotation it was sent.
                        client.getConnection().send(new net.minecraft.network.protocol.game.ServerboundMovePlayerPacket.Rot(
                            aim[0], aim[1], client.player.onGround(), client.player.horizontalCollision));
                    }
                    client.gameMode.releaseUsingItem(client.player);
                }
            });
            context.waitTick();
            double[] now = serverPlayer(server);
            if (t < 22) moved += Math.hypot(now[0] - last[0], now[2] - last[2]);
            last = now;
        }
        boolean drawn = true;
        context.waitTicks(2);
        double[] launch = server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.projectile.arrow.Arrow.class, new net.minecraft.world.phys.AABB(KX - 60, KY - 30, KZ - 60, KX + 60, KY + 30, KZ + 60))
            .stream().filter(a -> !arrowsBefore.contains(a.getId())).findFirst()
            .map(a -> { var v = a.getDeltaMovement(); return new double[] {Math.atan2(v.z, v.x) * 180.0 / Math.PI - 90.0,
                -Math.atan2(v.y, Math.hypot(v.x, v.z)) * 180.0 / Math.PI, v.length()}; }).orElse(null));
        context.waitTicks(40);
        float golemAfter = server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.animal.golem.IronGolem.class, new net.minecraft.world.phys.AABB(KX - 40, KY - 10, KZ - 40, KX + 40, KY + 10, KZ + 40))
            .stream().findFirst().map(g -> g.getHealth()).orElse(-1.0f));
        String yawErr = launch == null ? "no_arrow" : String.format("%.1f", net.minecraft.util.Mth.wrapDegrees((float) (launch[0] - aim[0])));
        String pitchErr = launch == null ? "-" : String.format("%.1f", launch[1] - aim[1]);
        return label + ": moved_while_drawing=" + String.format("%.2f", moved) + " arrow_yaw_err=" + yawErr
            + " arrow_pitch_vs_aim=" + pitchErr + " speed=" + (launch == null ? "-" : String.format("%.2f", launch[2]))
            + " golem " + golemBefore + "->" + golemAfter;
    }

    /** Eat cooked beef from the test thread while the legs are whatever runs. */
    private static String probeEat(ClientGameTestContext context, TestServerContext server) {
        int food = context.computeOnClient(client -> client.player.getFoodData().getFoodLevel());
        int before = countItem(context, "cooked_beef");
        double moved = 0.0;
        double[] last = serverPlayer(server);
        int ticks = 0;
        for (; ticks < 80; ticks++) {
            final int t = ticks;
            context.runOnClient(client -> {
                if (t == 0) {
                    for (int slot = 0; slot < 9; slot++) {
                        if (client.player.getInventory().getItem(slot).is(net.minecraft.world.item.Items.COOKED_BEEF)) {
                            client.player.getInventory().setSelectedSlot(slot);
                        }
                    }
                }
                client.options.keyUse.setDown(true);
                if (!client.player.isUsingItem()) client.gameMode.useItem(client.player, net.minecraft.world.InteractionHand.MAIN_HAND);
            });
            context.waitTick();
            double[] now = serverPlayer(server);
            moved += Math.hypot(now[0] - last[0], now[2] - last[2]);
            last = now;
            if (countItem(context, "cooked_beef") < before) break;
        }
        context.runOnClient(client -> client.options.keyUse.setDown(false));
        int after = countItem(context, "cooked_beef");
        int foodAfter = context.computeOnClient(client -> client.player.getFoodData().getFoodLevel());
        return "eat: food " + food + "->" + foodAfter + " beef " + before + "->" + after + " in " + ticks
            + " ticks, moved_while_eating=" + String.format("%.2f", moved);
    }

    /** The plan's circle can lie far from the Body; every point
     * 4-8 blocks from it was outside the circle and the call ended
     * no_safe_point again and again. Started 43 blocks outside on a strip that joins
     * the platform (one block higher out there), the Body walks into the
     * circle and then keeps moving inside it. */
    private static void keepMovingFromOutsideArea(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("clear @p");
        server.runCommand("forceload add " + (KX + 12) + " " + (KZ - 8) + " " + (KX + 64) + " " + (KZ + 8));
        keepMovingPlatform(context, server);
        int startX = KX + 55;
        try {
            server.runCommand(fill(KX + 13, KY - 1, KZ - 2, KX + 35, KY - 1, KZ + 2, "stone"));
            server.runCommand(fill(KX + 36, KY, KZ - 2, KX + 60, KY, KZ + 2, "stone"));
            server.runCommand("tp @p " + startX + ".5 " + (KY + 1) + " " + KZ + ".5");
            context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == startX, 300);
            JsonObject params = new JsonObject();
            JsonArray center = new JsonArray();
            center.add(KX + 0.5); center.add(KY); center.add(KZ + 0.5);
            params.add("center", center);
            params.addProperty("radius", 12);
            params.addProperty("sprint", true);
            params.addProperty("look_down", true);
            String id = body.startCommand("keepMoving", params, 1600);
            int enteredAt = -1, insideTicks = 0;
            double lowest = Double.MAX_VALUE;
            for (int tick = 0; tick < 700; tick++) {
                context.waitTick();
                double[] at = server.computeOnServer(s -> {
                    var player = s.getPlayerList().getPlayers().get(0);
                    return new double[] {player.getX(), player.getY(), player.getZ()};
                });
                JsonObject early = body.terminalIfAny(id);
                check(early == null, "keepMoving ended at tick " + tick + ": " + early);
                lowest = Math.min(lowest, at[1]);
                boolean inside = Math.hypot(at[0] - (KX + 0.5), at[2] - (KZ + 0.5)) <= 12.0;
                if (inside && enteredAt < 0) enteredAt = tick;
                if (inside) insideTicks++;
                if (tick % 50 == 0) System.out.println("MINEBOT_KEEP keepMovingFromOutsideArea tick " + tick + " at "
                    + Math.round(at[0] * 10) / 10.0 + "," + Math.round(at[1] * 10) / 10.0 + "," + Math.round(at[2] * 10) / 10.0);
            }
            body.cancel(id);
            JsonObject terminal = body.terminal(id, 100, () -> {});
            JsonObject moving = terminal.has("keep_moving") ? terminal.getAsJsonObject("keep_moving") : new JsonObject();
            int visited = moving.has("points_visited") ? moving.get("points_visited").getAsInt() : -1;
            String summary = "start_outside_by=" + (startX - KX - 12) + " entered_at_tick=" + enteredAt + " inside_ticks=" + insideTicks
                + " points_visited=" + visited + " lowest_y=" + lowest + " stop=" + terminal.get("status") + "/" + terminal.get("reason")
                + " keep_moving=" + moving;
            System.out.println("MINEBOT_KEEP keepMovingFromOutsideArea " + summary);
            check(enteredAt >= 0 && lowest >= KY - 0.6, "the Body did not walk into the circle: " + summary);
            check(visited >= 5, "too few points after entering: " + summary);
            check("canceled".equals(terminal.get("status").getAsString()), "the cancel was not honoured: " + summary);
            System.out.println("MINEBOT_KEEP PASS keepMovingFromOutsideArea " + summary);
        } finally {
            server.runCommand(fill(KX + 13, KY - 1, KZ - 2, KX + 60, KY + 2, KZ + 2, "air"));
            server.runCommand("forceload remove " + (KX + 12) + " " + (KZ - 8) + " " + (KX + 64) + " " + (KZ + 8));
            keepMovingCleanup(server);
        }
    }

    /** From the obsidian arrival platform, below the island and
     * apart from it, keep_moving toward the island never left the platform and
     * ended cannot_move (area_no_route, stalls), because the walk never
     * placed a block, while move_to bridged up in 15 s. Here a 5 by 5 platform
     * floats 5 blocks below and 3 blocks apart from a strip joined to the
     * circle's platform; the Body carries cobblestone. It must get into the
     * circle and then walk inside it without building there. */
    private static void keepMovingFromArrivalPlatform(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("clear @p");
        server.runCommand("forceload add " + (KX + 12) + " " + (KZ - 8) + " " + (KX + 40) + " " + (KZ + 8));
        keepMovingPlatform(context, server);
        int px = KX + 30, py = KY - 5;
        try {
            server.runCommand(fill(KX + 13, KY - 1, KZ - 2, KX + 24, KY - 1, KZ + 2, "stone"));
            server.runCommand(fill(px - 2, py - 1, KZ - 2, px + 2, py - 1, KZ + 2, "obsidian"));
            server.runCommand("give @p minecraft:cobblestone 64");
            server.runCommand("tp @p " + px + ".5 " + py + " " + KZ + ".5");
            context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == px
                && client.player.blockPosition().getY() == py, 300);
            JsonObject params = new JsonObject();
            JsonArray center = new JsonArray();
            center.add(KX + 0.5); center.add(KY); center.add(KZ + 0.5);
            params.add("center", center);
            params.addProperty("radius", 10);
            params.addProperty("sprint", true);
            params.addProperty("look_down", true);
            String id = body.startCommand("keepMoving", params, 1600);
            int enteredAt = -1, insideTicks = 0;
            for (int tick = 0; tick < 900; tick++) {
                context.waitTick();
                double[] at = server.computeOnServer(s -> {
                    var player = s.getPlayerList().getPlayers().get(0);
                    return new double[] {player.getX(), player.getY(), player.getZ()};
                });
                JsonObject early = body.terminalIfAny(id);
                check(early == null, "keepMoving ended at tick " + tick + ": " + early);
                check(at[1] > py - 3, "the Body fell off at tick " + tick);
                boolean inside = Math.hypot(at[0] - (KX + 0.5), at[2] - (KZ + 0.5)) <= 10.0;
                if (inside && enteredAt < 0) enteredAt = tick;
                if (inside) insideTicks++;
                if (tick % 50 == 0) System.out.println("MINEBOT_KEEP keepMovingFromArrivalPlatform tick " + tick + " at "
                    + Math.round(at[0] * 10) / 10.0 + "," + Math.round(at[1] * 10) / 10.0 + "," + Math.round(at[2] * 10) / 10.0);
            }
            body.cancel(id);
            JsonObject terminal = body.terminal(id, 100, () -> {});
            JsonObject moving = terminal.has("keep_moving") ? terminal.getAsJsonObject("keep_moving") : new JsonObject();
            int visited = moving.has("points_visited") ? moving.get("points_visited").getAsInt() : -1;
            int built = server.computeOnServer(s -> {
                var level = s.overworld();
                int n = 0;
                for (int x = KX - 12; x <= KX + 12; x++) for (int z = KZ - 12; z <= KZ + 12; z++)
                    for (int y = KY; y <= KY + 3; y++)
                        if (level.getBlockState(new net.minecraft.core.BlockPos(x, y, z)).is(net.minecraft.world.level.block.Blocks.COBBLESTONE)) n++;
                return n;
            });
            String summary = "entered_at_tick=" + enteredAt + " inside_ticks=" + insideTicks + " points_visited=" + visited
                + " built_inside=" + built + " stop=" + terminal.get("status") + "/" + terminal.get("reason") + " keep_moving=" + moving;
            System.out.println("MINEBOT_KEEP keepMovingFromArrivalPlatform " + summary);
            check(enteredAt >= 0, "the Body did not get into the circle: " + summary);
            check(visited >= 3, "too few points after entering: " + summary);
            check(built == 0, "the walk built inside the circle: " + summary);
            check("canceled".equals(terminal.get("status").getAsString()), "the cancel was not honoured: " + summary);
            System.out.println("MINEBOT_KEEP PASS keepMovingFromArrivalPlatform " + summary);
        } finally {
            server.runCommand(fill(KX + 13, KY - 7, KZ - 3, KX + 33, KY + 3, KZ + 3, "air"));
            server.runCommand("clear @p");
            server.runCommand("forceload remove " + (KX + 12) + " " + (KZ - 8) + " " + (KX + 40) + " " + (KZ + 8));
            keepMovingCleanup(server);
        }
    }

    /** keep_moving with look_down keeps the pitch the server sees on the ground while moving. */
    private static void keepMovingLookDown(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("clear @p");
        keepMovingPlatform(context, server);
        try {
            JsonObject params = new JsonObject();
            params.addProperty("radius", 10);
            params.addProperty("look_down", true);
            String id = body.startCommand("keepMoving", params, 800);
            java.util.List<Float> walking = new java.util.ArrayList<>();
            double[] last = {Double.NaN, Double.NaN};
            for (int tick = 0; tick < 300; tick++) {
                context.waitTick();
                float pitch = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getXRot());
                double[] xz = server.computeOnServer(s -> {
                    var player = s.getPlayerList().getPlayers().get(0);
                    return new double[] {player.getX(), player.getZ()};
                });
                if (!Double.isNaN(last[0]) && Math.hypot(xz[0] - last[0], xz[1] - last[1]) > 0.02) walking.add(pitch);
                last[0] = xz[0];
                last[1] = xz[1];
            }
            body.cancel(id);
            JsonObject terminal = body.terminal(id, 100, () -> {});
            float min = walking.stream().min(Float::compare).orElse(Float.NaN);
            float max = walking.stream().max(Float::compare).orElse(Float.NaN);
            String summary = "walking_ticks=" + walking.size() + " server_pitch=" + min + ".." + max + " stop=" + terminal.get("status")
                + " keep_moving=" + terminal.get("keep_moving");
            check(walking.size() >= 150, "too few walking ticks: " + summary);
            check(min >= 55.0f, "keep_moving with look_down looked up: " + summary);
            System.out.println("MINEBOT_KEEP PASS keepMovingLookDown " + summary);
        } finally {
            keepMovingCleanup(server);
        }
    }

    private static String shotSummary(JsonObject result) {
        StringBuilder out = new StringBuilder();
        for (String key : new String[] {"status", "reason", "lead_blocks", "predicted_target_pos", "last_shot", "shots"}) {
            if (result.has(key)) out.append(key).append('=').append(result.get(key)).append(' ');
        }
        return out.toString();
    }

    private static String movingTarget(ClientGameTestContext context, TestServerContext server, int px, int pz) {
        context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(64),
            entity -> entity.getType() == net.minecraft.world.entity.EntityType.IRON_GOLEM).isEmpty(), 100);
        // Motion alone does not move an armor stand (first run: it stood still
        // and was hit with zero lead); a repeating command block teleports a
        // still iron golem (1.4 wide; a crystal's position never reaches the
        // client) 0.25 blocks a tick across the line of sight instead.
        server.runCommand("setblock " + (px + 30) + " " + (Y - 4) + " " + (pz - 12)
            + " minecraft:repeating_command_block{auto:1b,Command:\"execute as @e[tag=lead] at @s run tp @s ~ ~ ~0.25\"}");
        server.runCommand("summon minecraft:iron_golem " + (px + 30) + ".5 " + (Y + 1) + " " + (pz - 8)
            + ".5 {NoAI:1b,NoGravity:1b,Silent:1b,Tags:[\"lead\"]}");
        context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(64),
            entity -> entity.getType() == net.minecraft.world.entity.EntityType.IRON_GOLEM).size() == 1, 100);
        return context.computeOnClient(client -> client.level.getEntities(client.player,
            client.player.getBoundingBox().inflate(64),
            entity -> entity.getType() == net.minecraft.world.entity.EntityType.IRON_GOLEM)
            .stream().findFirst().orElseThrow().getUUID().toString());
    }

    /** A dragon beyond 32 blocks by its parts was offered to shoot
     * and then not found (searched within 32); thrown by it, the Body
     * had no fact that it was falling. A dragon held 40+ blocks off is found and
     * shot without walking up to it; a fall says what lies below. */
    private static void farDragonAndFall(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:bow");
        server.runCommand("give @p minecraft:arrow 8");
        int px = X - 4, pz = Z + 4;
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "arrow") == 8, 200);
        server.runCommand("summon minecraft:ender_dragon " + (px + 48) + " " + (Y + 6) + " " + pz + " {NoAI:1b}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(64),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).isEmpty(), 200);
        try {
            JsonObject dragon = null;
            for (var value : body.state().getAsJsonArray("entities")) {
                if ("ender_dragon".equals(value.getAsJsonObject().get("type").getAsString())) dragon = value.getAsJsonObject();
            }
            check(dragon != null && dragon.get("nearest_dist").getAsDouble() > 32.0,
                "the dragon is not beyond the old 32-block search: " + dragon);
            JsonObject params = new JsonObject();
            params.addProperty("target_id", dragon.get("id").getAsString());
            params.addProperty("weapon", "bow");
            params.addProperty("max_range", 64);
            double[] start = context.computeOnClient(client -> new double[] {client.player.getX(), client.player.getZ()});
            JsonObject terminal = body.command("rangedAttack", params, 300);
            double moved = context.computeOnClient(client -> Math.hypot(client.player.getX() - start[0], client.player.getZ() - start[1]));
            String reason = terminal.get("reason").getAsString();
            check(!reason.equals("target_not_found") && !reason.equals("target_lost") && moved < 1.0
                && terminal.get("shots").getAsInt() == 1,
                "the far dragon shot ended " + terminal.get("status") + " " + reason + " shots " + terminal.get("shots") + " moved " + moved + " from " + start[0] + "," + start[1]);
            System.out.println("MINEBOT_RANGED PASS farDragon nearest " + dragon.get("nearest_dist") + " ended " + reason
                + " shots " + terminal.get("shots"));
        } finally {
            server.runCommand("kill @e[type=minecraft:ender_dragon]");
        }
        server.runCommand("effect give @p minecraft:resistance 30 4 true");
        server.runCommand("tp @p " + px + ".5 " + (Y + 14) + " " + pz + ".5");
        JsonObject fall = null;
        for (int tick = 0; tick < 80 && fall == null; tick++) {
            JsonObject state = body.state();
            if (state.has("fall")) fall = state.getAsJsonObject("fall");
            else context.waitTick();
        }
        check(fall != null && fall.has("ground_below") && fall.get("ground_below").getAsDouble() > 0.0
            && fall.has("lands_on") && !fall.has("void_below"), "no fall fact while falling: " + fall);
        context.waitFor(client -> client.player.onGround(), 200);
        check(!body.state().has("fall"), "a fall fact stayed after landing");
        System.out.println("MINEBOT_FALL PASS farDragonAndFall fall " + fall);
    }

    /**
     * A drop onto a lava pool: the fall is said to end in the lava, at the
     * lava's cell, not on the stone under it (lava has no collision shape).
     */
    private static void fallIntoLava(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        int px = X + 11, pz = Z + 9;
        server.runCommand(fill(px - 1, Y - 1, pz - 1, px + 1, Y - 1, pz + 1, "lava"));
        server.runCommand("effect give @p minecraft:fire_resistance 60 0 true");
        server.runCommand("effect give @p minecraft:resistance 30 4 true");
        server.runCommand("tp @p " + px + ".5 " + (Y + 12) + " " + pz + ".5");
        JsonObject fall = null;
        for (int tick = 0; tick < 80 && fall == null; tick++) {
            JsonObject state = body.state();
            if (state.has("fall") && state.getAsJsonObject("fall").has("lands_on")) fall = state.getAsJsonObject("fall");
            else context.waitTick();
        }
        try {
            check(fall != null && "lava".equals(fall.get("lands_on").getAsString()) && fall.has("into_liquid")
                && fall.getAsJsonArray("landing_cell").get(1).getAsInt() == Y - 1
                && fall.getAsJsonArray("landing_cell").get(0).getAsInt() == px
                && fall.getAsJsonArray("landing_cell").get(2).getAsInt() == pz,
                "a fall onto lava not said as ending in the lava at " + px + "," + (Y - 1) + "," + pz + ": " + fall);
            System.out.println("MINEBOT_FALL PASS fallIntoLava fall " + fall);
        } finally {
            context.waitFor(client -> client.player.isInLava() || client.player.onGround(), 200);
            server.runCommand(fill(px - 1, Y - 1, pz - 1, px + 1, Y - 1, pz + 1, "stone"));
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
            context.waitTicks(20);
            server.runCommand("effect clear @p");
        }
    }

    /** A 30-block fall onto stone kills a Body with 20 health and no armour;
     * cushionFall, started as it falls, pours the bucket in time and it lands
     * in the water unhurt. */
    private static void cushionFall(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("effect clear @p");
        int px = X - 4, pz = Z + 4;
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.getHealth() >= 20.0f, 200);
        // One bucket for both falls: after each landing cushionFall itself takes
        // the water it poured back (left to a later choice, it was not).
        server.runCommand("give @p minecraft:water_bucket");
        context.waitFor(client -> countItem(client, "water_bucket") == 1, 100);
        for (int height : new int[] {30, 50}) {
        server.runCommand("tp @p " + px + ".5 " + (Y + height) + " " + pz + ".5");
        context.waitFor(client -> !client.player.onGround() && client.player.getY() > Y + height - 5, 100);
        try {
            JsonObject params = new JsonObject();
            params.addProperty("item", "water_bucket");
            JsonObject terminal = body.command("cushionFall", params, 400);
            context.waitTicks(10);
            float health = context.computeOnClient(client -> client.player.getHealth());
            boolean alive = context.computeOnClient(client -> client.player.isAlive());
            check(alive && health >= 19.0f && "cushioned".equals(terminal.get("reason").getAsString())
                && terminal.has("cushion_at"),
                "the " + height + "-block fall ended " + terminal.get("status") + " " + terminal.get("reason") + " at "
                + terminal.get("cushion_at") + " health " + health);
            int full = countItem(context, "water_bucket");
            String seen = context.computeOnClient(client -> "buckets " + countItem(client, "bucket") + " pitch " + client.player.getXRot()
                + " feet " + client.player.blockPosition() + " cell " + client.level.getFluidState(client.player.blockPosition()).getType());
            check(full == 1 && terminal.has("water_taken_back") && terminal.get("water_taken_back").getAsBoolean(),
                "after landing from " + height + " the water was not taken back: water_taken_back "
                + terminal.get("water_taken_back") + " water buckets " + full + " " + seen);
            System.out.println("MINEBOT_FALL PASS cushionFall from " + height + " water at " + terminal.get("cushion_at")
                + " health " + health + ", water taken back");
        } finally {
            server.runCommand(fill(px - 3, Y, pz - 3, px + 3, Y + 2, pz + 3, "air"));
            arena(server);
            server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
            context.waitFor(client -> client.player.onGround(), 100);
        }
        }
    }

    private static net.minecraft.world.entity.Entity crystalNear(net.minecraft.client.Minecraft client, int[] at) {
        for (var entity : client.level.entitiesForRendering()) {
            if (entity.getType() == net.minecraft.world.entity.EntityType.END_CRYSTAL && !entity.isRemoved()
                && entity.distanceToSqr(at[0] + 0.5, at[1], at[2] + 0.5) < 4.0) return entity;
        }
        return null;
    }

    // Fails if dropItem no longer resolves target_uuid and aims the thrown stack at that entity.
    private static void discardItemTowardPiglin(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p armor.head with minecraft:golden_helmet");
        server.runCommand("give @p minecraft:gold_ingot 3");
        server.runCommand("summon minecraft:piglin " + (X + 8) + ".5 " + Y + " " + (Z + 4) + ".5 {IsImmuneToZombification:1b}");
        context.waitFor(client -> countItem(client, "gold_ingot") == 3, 200);
        String piglinId = context.computeOnClient(client -> java.util.stream.StreamSupport.stream(client.level.entitiesForRendering().spliterator(), false)
            .filter(entity -> entity.getType() == net.minecraft.world.entity.EntityType.PIGLIN)
            .findFirst().orElseThrow().getUUID().toString());
        JsonObject params = new JsonObject();
        Integer goldSlot = context.computeOnClient(client -> {
            for (int slot = 0; slot < 9; slot++) {
                if (client.player.getInventory().getItem(slot).is(net.minecraft.world.item.Items.GOLD_INGOT)) return slot;
            }
            throw new AssertionError("gold ingot missing from hotbar");
        });
        params.addProperty("slot", (Number) goldSlot);
        params.addProperty("mode", "one");
        params.addProperty("target_uuid", piglinId);
        // dropItem is a primitive on the wire, as InventoryTransactions sends it.
        body.primitive("dropItem", params);
        // The server is read from the test thread only, so poll it tick by tick.
        for (int tick = 0; tick < 160 && !server.computeOnServer(s -> {
            var piglins = s.overworld().getEntitiesOfClass(net.minecraft.world.entity.monster.piglin.Piglin.class,
                new net.minecraft.world.phys.AABB(X, Y, Z, X + 16, Y + 8, Z + 16));
            var drops = s.overworld().getEntitiesOfClass(net.minecraft.world.entity.item.ItemEntity.class,
                new net.minecraft.world.phys.AABB(X, Y, Z, X + 16, Y + 8, Z + 16));
            return piglins.stream().anyMatch(p -> p.getOffhandItem().is(net.minecraft.world.item.Items.GOLD_INGOT)
                || p.getMainHandItem().is(net.minecraft.world.item.Items.GOLD_INGOT)) || drops.isEmpty();
        }); tick++) context.waitTick();
        check(countItem(context, "gold_ingot") < 3, "Body inventory still has all three ingots");
        check(server.computeOnServer(s -> {
            var player = s.getPlayerList().getPlayers().getFirst();
            if (!player.getItemBySlot(net.minecraft.world.entity.EquipmentSlot.HEAD).is(net.minecraft.world.item.Items.GOLDEN_HELMET)) return false;
            var piglins = s.overworld().getEntitiesOfClass(net.minecraft.world.entity.monster.piglin.Piglin.class,
                new net.minecraft.world.phys.AABB(X, Y, Z, X + 16, Y + 8, Z + 16));
            var drops = s.overworld().getEntitiesOfClass(net.minecraft.world.entity.item.ItemEntity.class,
                new net.minecraft.world.phys.AABB(X, Y, Z, X + 16, Y + 8, Z + 16));
            return piglins.stream().anyMatch(p -> p.getOffhandItem().is(net.minecraft.world.item.Items.GOLD_INGOT)
                || p.getMainHandItem().is(net.minecraft.world.item.Items.GOLD_INGOT)) || drops.isEmpty();
        }), "piglin did not hold gold and dropped ingots remained");
    }

    // Fails if dropItem executes its inventory throw before resolving the target UUID.
    private static void discardItemUnknownTargetDropsNothing(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:gold_ingot 3");
        context.waitFor(client -> countItem(client, "gold_ingot") == 3, 200);
        int before = countItem(context, "gold_ingot");
        JsonObject params = new JsonObject();
        Integer goldSlot = context.computeOnClient(client -> {
            for (int slot = 0; slot < 9; slot++) {
                if (client.player.getInventory().getItem(slot).is(net.minecraft.world.item.Items.GOLD_INGOT)) return slot;
            }
            throw new AssertionError("gold ingot missing from hotbar");
        });
        params.addProperty("slot", (Number) goldSlot);
        params.addProperty("mode", "one");
        params.addProperty("target_uuid", "00000000-0000-0000-0000-000000000000");
        JsonObject reply = body.primitiveReply("dropItem", params);
        check(!"primitive".equals(reply.has("type") ? reply.get("type").getAsString() : "")
            && reply.toString().contains("target_not_found"), "unknown target drop was " + reply);
        check(countItem(context, "gold_ingot") == before, "gold ingot left inventory for unseen target");
    }

    /** A crystal on its place 72 blocks off, past the 64-block read: the
     * entity read still lists it, with its distance and whether it is in
     * sight, so a job to clear them does not read it as none standing. */
    private static void farCrystalListed(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("tp @p " + X + ".5 " + Y + " " + Z + ".5");
        int cx = X + 72;
        server.runCommand("forceload add " + cx + " " + Z);
        server.runCommand(fill(cx - 1, Y - 1, Z - 1, cx + 1, Y - 1, Z + 1, "obsidian"));
        server.runCommand("summon minecraft:end_crystal " + cx + ".5 " + Y + " " + Z + ".5 {ShowBottom:0b}");
        try {
            context.waitFor(client -> {
                for (var entity : client.level.entitiesForRendering())
                    if (entity instanceof net.minecraft.world.entity.boss.enderdragon.EndCrystal) return true;
                return false;
            }, 400);
            JsonObject crystal = null;
            for (var value : body.state().getAsJsonArray("entities")) {
                JsonObject candidate = value.getAsJsonObject();
                if ("end_crystal".equals(candidate.get("type").getAsString())) crystal = candidate;
            }
            check(crystal != null && crystal.get("dist2").getAsDouble() > 64.0 * 64.0 && crystal.has("in_sight"),
                "a crystal 72 blocks off was not in the entity read: " + crystal);
            System.out.println("MINEBOT_END PASS farCrystalListed dist=" + String.format(java.util.Locale.ROOT, "%.1f",
                Math.sqrt(crystal.get("dist2").getAsDouble())) + " in_sight=" + crystal.get("in_sight"));
        } finally {
            server.runCommand("kill @e[type=minecraft:end_crystal]");
            server.runCommand("forceload remove " + cx + " " + Z);
        }
    }

    private static void dragonFacts(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("summon minecraft:ender_dragon " + (X + 12) + " " + (Y + 8) + " " + Z);
        context.waitFor(client -> !client.level.getEntities(client.player,
            client.player.getBoundingBox().inflate(64), entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).isEmpty(), 200);
        JsonObject state = body.state();
        JsonArray entities = state.getAsJsonArray("entities");
        JsonObject dragon = null;
        for (var value : entities) {
            JsonObject candidate = value.getAsJsonObject();
            if ("ender_dragon".equals(candidate.get("type").getAsString())) dragon = candidate;
        }
        check(dragon != null, "client state omitted the summoned dragon: " + state);
        check(dragon.has("phase_id") && dragon.get("phase_id").isJsonPrimitive(), "dragon phase id missing: " + dragon);
        check(dragon.has("phase") && !dragon.get("phase").getAsString().isBlank(), "dragon phase missing: " + dragon);
        JsonArray head = dragon.getAsJsonArray("head_pos");
        check(head != null && head.size() == 3, "dragon head position missing: " + dragon);
        // The creature facts every kind gets.
        check(dragon.has("max_health") && dragon.get("max_health").getAsDouble() == 200.0, "dragon max health: " + dragon);
        check(dragon.has("boss") && dragon.get("boss").getAsBoolean(), "dragon not said as a boss: " + dragon);
        check(dragon.has("velocity") && dragon.getAsJsonArray("velocity").size() == 3, "dragon velocity missing: " + dragon);
        check(dragon.has("facing_body") && dragon.has("approaching"), "dragon bearing missing: " + dragon);
        double centre = Math.sqrt(dragon.get("dist2").getAsDouble());
        check(dragon.has("nearest_dist") && dragon.get("nearest_dist").getAsDouble() < centre,
            "the nearest part was not nearer than the centre: " + dragon);
        check(Double.isFinite(head.get(0).getAsDouble()) && Double.isFinite(head.get(1).getAsDouble())
            && Double.isFinite(head.get(2).getAsDouble()), "dragon head position is not finite: " + dragon);
    }

    /** An active stronghold ring. The floor outside the two adjacent eyes
     * can be a whole block below the launch step. */
    private static void walkThroughRing(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int x = X + 8, z = Z + 4;
        String overworld = "execute in minecraft:overworld run ";
        try {
            for (String goal : new String[]{"portal:" + (x - 1) + ":" + Y + ":" + (z + 1),
                    "near:" + x + ":" + Y + ":" + (z + 1) + ":0", "portal:nearest"}) {
                server.runCommand(overworld + "tp @a " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
                context.waitFor(c -> c.player != null
                    && c.player.level().dimension().identifier().toString().equals("minecraft:overworld"), 400);
                arena(server);
                server.runCommand("clear @p");
                server.runCommand(fill(x - 2, Y - 1, z - 2, x + 2, Y - 1, z + 2, "air"));
                server.runCommand(fill(x - 1, Y - 2, z - 1, x + 1, Y - 2, z + 1, "lava"));
                server.runCommand(fill(x - 2, Y - 1, z + 1, x, Y - 1, z + 1, "cobblestone"));
                for (int sign : new int[]{-1, 1}) {
                    int edgeX = x + sign * 2, edgeZ = z + sign * 2;
                    server.runCommand(fill(edgeX, Y, z - 1, edgeX, Y, z + 1,
                        "end_portal_frame[eye=true,facing=" + (sign > 0 ? "west" : "east") + "]"));
                    server.runCommand(fill(x - 1, Y, edgeZ, x + 1, Y, edgeZ,
                        "end_portal_frame[eye=true,facing=" + (sign > 0 ? "north" : "south") + "]"));
                }
                server.runCommand(fill(x - 1, Y, z - 1, x + 1, Y, z + 1, "end_portal"));
                BlockPos start = goal.startsWith("near") ? new BlockPos(x - 3, Y, z + 1)
                    : new BlockPos(x - 2, Y - 1, z + 2);
                standAt(context, server, start);
                context.waitTicks(120);
                JsonObject result = body.awaitCommand(body.startObjective(goal, 440), 550);
                String dimension = context.computeOnClient(c -> c.player.level().dimension().identifier().toString());
                System.out.println("MINEBOT_STEP ring " + goal + " " + ended(result) + " at=" + feet(context)
                    + " dimension=" + dimension);
                check("completed".equals(result.get("status").getAsString())
                    && "entered_portal".equals(result.get("reason").getAsString())
                    && "minecraft:the_end".equals(dimension), "failed ring crossing from " + start + " " + ended(result));
            }
            System.out.println("MINEBOT_STEP PASS walkThroughRing");
        } finally {
            server.runCommand(overworld + "tp @a " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
            context.waitFor(c -> c.player != null
                && c.player.level().dimension().identifier().toString().equals("minecraft:overworld"), 400);
            arena(server);
        }
    }

    /** A placed bed is used through the same useItem primitive that use_on_block sends. */
    /** Move_to the overworld
     * end_portal cell was refused, Baritone does not walk into a portal block.
     * An end_portal set into the floor (a 1x1 hole, as the staging's setblock),
     * the walk to its cell (move_to: near radius 0) goes beside it, steps in and
     * ends in the End; once from 6 blocks off, once from the cell beside it. */
    private static void walkIntoEndPortal(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int portalX = X + 9, portalZ = Z + 4;
        String overworld = "execute in minecraft:overworld run ";
        try {
            for (int[] start : new int[][] {{portalX - 6, portalZ}, {portalX - 1, portalZ}}) {
                server.runCommand(overworld + "tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
                context.waitFor(client -> client.player != null
                    && client.player.level().dimension().identifier().toString().equals("minecraft:overworld")
                    && client.player.onGround(), 400);
                arena(server);
                server.runCommand("setblock " + portalX + " " + (Y - 1) + " " + portalZ + " minecraft:end_portal");
                server.runCommand("tp @p " + start[0] + ".5 " + Y + " " + start[1] + ".5");
                context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == start[0]
                    && client.player.blockPosition().getZ() == start[1], 200);
                // A player that just changed dimension waits before a portal takes it again.
                context.waitTicks(120);
                String goal = "near:" + portalX + ":" + (Y - 1) + ":" + portalZ + ":0";
                JsonObject terminal = body.awaitCommand(body.startObjective(goal, 600), 700);
                context.waitFor(client -> client.player != null
                    && client.player.level().dimension().identifier().toString().equals("minecraft:the_end"), 200);
                String dimension = context.computeOnClient(client -> client.player.level().dimension().identifier().toString());
                check("completed".equals(terminal.get("status").getAsString())
                    && "entered_portal".equals(terminal.get("reason").getAsString())
                    && "minecraft:the_end".equals(dimension),
                    "walk into the end portal from " + start[0] + "," + start[1] + " ended " + terminal.get("status")
                        + " " + terminal.get("reason") + " in " + dimension);
                System.out.println("MINEBOT_PORTAL PASS walkIntoEndPortal from=" + (portalX - start[0])
                    + " status=" + terminal.get("status") + " reason=" + terminal.get("reason") + " dimension=" + dimension);
            }
        } finally {
            server.runCommand(overworld + "tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
            context.waitFor(client -> client.player != null
                && client.player.level().dimension().identifier().toString().equals("minecraft:overworld"), 400);
            arena(server);
        }
    }

    /** Capture the same client facts used for the Decision option comparison, before any click. */
    private static void endOptions(ClientGameTestContext context, TestServerContext server, BodyIpc body,
                                   String end, BlockPos bed) {
        for (boolean incoming : new boolean[]{false, true}) {
            if (incoming) {
                server.runCommand(end + "summon dragon_fireball 1004.5 120.65 990.5 "
                    + "{Motion:[0.0d,0.0d,0.35d],acceleration_power:0.1d}");
            }
            JsonObject state = body.state();
            if (incoming) {
                for (int i = 0; i < 18 && state.getAsJsonArray("projectiles").isEmpty(); i++) {
                    context.waitTick();
                    state = body.state();
                }
            }
            JsonObject sample = new JsonObject();
            for (String key : java.util.List.of("dimension", "position", "health", "food", "steps", "entities",
                "projectiles", "exposure_here", "on_ground", "inventory")) sample.add(key, state.get(key));
            // placeBlock above returned a receipt and the client still sees that bed.
            check(context.computeOnClient(c -> c.level.getBlockState(bed).is(net.minecraft.world.level.block.Blocks.WHITE_BED)),
                "bed missing at sample");
            sample.add("placed_bed", xyz(bed));
            System.out.println("MINEBOT_END_SAMPLE " + sample);
            check(!sample.getAsJsonArray("steps").isEmpty() && sample.getAsJsonArray("entities").toString().contains("ender_dragon")
                && sample.getAsJsonArray("projectiles").isEmpty() != incoming, "missing End sample incoming=" + incoming);
            check(sample.getAsJsonArray("entities").toString().contains("\"arena_wide_pursuit\":true"),
                "missing pursuit mechanism");
            check(sample.getAsJsonArray("entities").toString().contains("\"head_pos\""),
                "measured head missing");
            if (incoming) {
                JsonObject ball = sample.getAsJsonArray("projectiles").get(0).getAsJsonObject();
                check(ball.has("impact_pos") && ball.get("area_radius").getAsDouble() == 3.0,
                    "missing area forecast " + ball);
            }
            System.out.println("MINEBOT_VERIFY endOptions incoming=" + incoming + " bed=" + bed
                + " steps=" + sample.getAsJsonArray("steps").size() + " shots=" + sample.getAsJsonArray("projectiles"));
        }
    }

    private static void endBedExplodesNearDragon(ClientGameTestContext context, TestServerContext server, BodyIpc body,
                                                 boolean sampleOnly) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        // 1000 blocks off the exit portal: no dragon fight starts there. The End's
        // chunks are not loaded until asked, and a fill into them is refused.
        int ex = X + 1000, ez = Z + 1000;
        int px = ex + 3, pz = ez + 4;
        String end = "execute in minecraft:the_end run ";
        server.runCommand(end + "forceload add " + (ex - 16) + " " + (ez - 16) + " " + (ex + 16) + " " + (ez + 16));
        context.waitTicks(40);
        server.runCommand(end + fill(ex - 6, Y - 1, ez - 6, ex + 14, Y + 6, ez + 12, "air"));
        server.runCommand(end + fill(ex - 6, Y - 2, ez - 6, ex + 14, Y - 1, ez + 12, "stone"));
        server.runCommand(end + "tp @p " + px + ".5 " + Y + " " + pz + ".5");
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:white_bed");
        context.waitFor(client -> client.player != null && client.player.level().dimension().identifier().toString().equals("minecraft:the_end")
            && client.player.onGround() && countItem(client, "white_bed") == 1, 300);
        BlockPos bed = new BlockPos(ex + 6, Y, ez + 4);
        JsonObject place = new JsonObject();
        place.add("target", xyz(bed));
        place.addProperty("block_type", "white_bed");
        JsonObject placed = body.command("placeBlock", place, 300);
        check("completed".equals(placed.get("status").getAsString()), "bed placement ended " + placed);
        context.waitFor(client -> client.level.getBlockState(bed).getBlock() == net.minecraft.world.level.block.Blocks.WHITE_BED, 100);

        // The wall is between the Body and the dragon while the bed remains clickable from the side.
        server.runCommand(end + "setblock " + (ex + 5) + " " + Y + " " + (ez + 5) + " minecraft:obsidian");
        server.runCommand(end + "setblock " + (ex + 5) + " " + (Y + 1) + " " + (ez + 5) + " minecraft:obsidian");
        server.runCommand(end + "summon minecraft:ender_dragon " + (ex + 6) + " " + (Y + 2) + " " + (ez + 8) + " {NoAI:1b,Health:200.0f}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).isEmpty(), 200);
        server.runCommand(end + "tp @p " + (ex + 4) + ".5 " + Y + " " + (ez + 3) + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == ex + 4, 100);
        if (sampleOnly) {
            // NoAI does not position the parts. Check both the absent and measured head facts.
            JsonArray unplaced = body.state().getAsJsonArray("entities");
            check(!unplaced.toString().contains("\"head_pos\""), "unplaced head reported " + unplaced);
            double hx = bed.getX() + 0.5, hy = bed.getY() + 1.5, hz = bed.getZ() + 2.5;
            server.computeOnServer(s -> {
                var level = s.getLevel(net.minecraft.world.level.Level.END);
                for (var d : level.getEntitiesOfClass(net.minecraft.world.entity.boss.enderdragon.EnderDragon.class,
                        new net.minecraft.world.phys.AABB(bed).inflate(16))) d.head.setPos(hx, hy, hz);
                return null;
            });
            context.runOnClient(client -> {
                for (var e : client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
                        entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon))
                    ((net.minecraft.world.entity.boss.enderdragon.EnderDragon) e).head.setPos(hx, hy, hz);
            });
            context.waitTicks(2);
            System.out.println("MINEBOT_VERIFY unplacedHead=omitted head=" + hx + "," + hy + "," + hz);
            endOptions(context, server, body, end, bed);
            return;
        }
        float before = context.computeOnClient(client -> client.player.getHealth());
        JsonObject look = new JsonObject();
        look.add("target", xyz(new net.minecraft.world.phys.Vec3(bed.getX() + 0.5, bed.getY() + 0.5, bed.getZ() + 0.5)));
        body.primitive("lookAt", look);
        JsonObject use = new JsonObject();
        use.addProperty("mode", "once");
        use.addProperty("ticks", 1);
        JsonObject exploded = body.command("useItem", use, 200);
        context.waitFor(client -> client.level.getBlockState(bed).isAir(), 100);
        float after = context.computeOnClient(client -> client.player.getHealth());
        double dragonHealth = context.computeOnClient(client -> client.level.getEntities(client.player,
            client.player.getBoundingBox().inflate(16), entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon)
            .stream().mapToDouble(entity -> ((net.minecraft.world.entity.boss.enderdragon.EnderDragon) entity).getHealth()).findFirst().orElse(0.0));
        server.runCommand(end + "kill @e[type=minecraft:ender_dragon]");
        server.runCommand(end + "forceload remove " + (ex - 16) + " " + (ez - 16) + " " + (ex + 16) + " " + (ez + 16));
        check("completed".equals(exploded.get("status").getAsString())
            && dragonHealth < 200.0 && after > 4.0f,
            "End bed did not explode near the dragon: " + exploded + " health " + before + " -> " + after
                + " dragon=" + dragonHealth);
        System.out.println("MINEBOT_END_BED PASS endBedExplodesNearDragon body_health=" + before + " -> " + after
            + " dragon_health=" + dragonHealth);
    }

    private static JsonArray xyz(BlockPos pos) {
        JsonArray result = new JsonArray();
        result.add(pos.getX()); result.add(pos.getY()); result.add(pos.getZ());
        return result;
    }

    private static JsonArray xyz(net.minecraft.world.phys.Vec3 pos) {
        JsonArray result = new JsonArray();
        result.add(pos.x); result.add(pos.y); result.add(pos.z);
        return result;
    }

    /** Exercises the dedicated jump/place controller used by pillar_up. */
    /** On uneven End ground the Body arrived 0.4 off its cell's
     * centre and pillarUp ended displaced at once, again and again, nothing raised.
     * Started 0.4 off centre beside a one-block step, it shuffles onto the
     * centre and raises ten blocks. */
    /** A shove while pillaring: back to the centre, the column goes on. */
    /** Pushed two blocks aside on the same floor before the first block: the column starts again there. */
    private static void pillarPushedAside(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:cobblestone 4");
        int px = X + 5, pz = Z + 4;
        try {
            server.runCommand(fill(px - 3, Y, pz - 3, px + 3, Y + 6, pz + 3, "air"));
            server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
            context.waitFor(client -> client.player.onGround() && countItem(client, "cobblestone") == 4, 200);
            JsonObject params = new JsonObject();
            params.addProperty("blocks", 1);
            JsonArray scaffold = new JsonArray();
            scaffold.add("cobblestone");
            params.add("scaffold_blocks", scaffold);
            boolean[] pushed = {false};
            int[] polls = {0};
            JsonObject terminal = body.terminal(body.startCommand("pillarUp", params, 400), 440, () -> {
                // After the column is chosen (the run's first tick), before the jump.
                if (pushed[0] || ++polls[0] < 2) return;
                // As a blow lands: two and a half blocks east on the same floor.
                server.runCommand("tp @p " + (px + 3) + " " + Y + " " + pz + ".5");
                pushed[0] = true;
            });
            String atNew = block(server, new BlockPos(px + 3, Y, pz));
            String atOld = block(server, new BlockPos(px, Y, pz));
            String summary = "status=" + terminal.get("status") + " reason=" + terminal.get("reason")
                + " new=" + atNew + " old=" + atOld + " pillar=" + terminal.get("pillar");
            check("completed".equals(terminal.get("status").getAsString()) && "cobblestone".equals(atNew)
                && terminal.getAsJsonObject("pillar").get("recentred").getAsInt() >= 1,
                "pillar pushed aside: " + summary);
            System.out.println("MINEBOT_PROTECTION PASS pillarPushedAside " + summary);
        } finally {
            server.runCommand(fill(px - 3, Y, pz - 3, px + 3, Y + 6, pz + 3, "air"));
        }
    }

    private static void pillarShovedMidColumn(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:cobblestone 12");
        int px = X + 5, pz = Z + 4;
        try {
            server.runCommand(fill(px - 2, Y, pz - 2, px + 2, Y + 14, pz + 2, "air"));
            server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
            context.waitFor(client -> client.player.onGround() && countItem(client, "cobblestone") == 12, 200);
            JsonObject params = new JsonObject();
            params.addProperty("blocks", 8);
            JsonArray scaffold = new JsonArray();
            scaffold.add("cobblestone");
            params.add("scaffold_blocks", scaffold);
            boolean[] shoved = {false};
            double[] offAfter = {0.0};
            JsonObject terminal = body.terminal(body.startCommand("pillarUp", params, 1200), 1240, () -> {
                if (shoved[0]) {
                    offAfter[0] = Math.max(offAfter[0], context.computeOnClient(client ->
                        Math.hypot(client.player.getX() - (px + 0.5), client.player.getZ() - (pz + 0.5))));
                    return;
                }
                boolean ready = context.computeOnClient(client -> client.player.onGround()
                    && client.player.getY() >= Y + 4 - 0.01);
                if (ready) {
                    // A knockback-like push east while standing on the column top.
                    context.runOnClient(client -> client.player.setDeltaMovement(0.07, 0.0, 0.0));
                    shoved[0] = true;
                }
            });
            int feetY = context.computeOnClient(client -> client.player.blockPosition().getY());
            int placed = 0;
            for (int i = 0; i < 8; i++) {
                if ("cobblestone".equals(block(server, new BlockPos(px, Y + i, pz)))) placed++;
            }
            String summary = "status=" + terminal.get("status") + " reason=" + terminal.get("reason")
                + " shoved=" + shoved[0] + " max_off_after_shove=" + Math.round(offAfter[0] * 100) / 100.0
                + " feet_y=" + feetY + " (start " + Y + ") column_blocks=" + placed + " pillar=" + terminal.get("pillar");
            check(shoved[0] && offAfter[0] > 0.3, "the shove did not move the Body off centre: " + summary);
            check("completed".equals(terminal.get("status").getAsString()) && feetY == Y + 8 && placed == 8
                && terminal.getAsJsonObject("pillar").get("recentred").getAsInt() >= 1, "pillar after a shove: " + summary);
            System.out.println("MINEBOT_PROTECTION PASS pillarShovedMidColumn " + summary);
        } finally {
            server.runCommand(fill(px - 2, Y, pz - 2, px + 2, Y + 14, pz + 2, "air"));
            arena(server);
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
            context.waitFor(client -> client.player.onGround(), 200);
        }
    }

    private static void pillarFromOffCentre(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:cobblestone 12");
        int px = X + 5, pz = Z + 4;
        try {
            server.runCommand(fill(px - 2, Y, pz - 2, px + 2, Y + 14, pz + 2, "air"));
            server.runCommand("setblock " + (px + 1) + " " + Y + " " + pz + " minecraft:stone");      // a step east
            server.runCommand("setblock " + (px - 1) + " " + (Y - 1) + " " + (pz + 1) + " minecraft:air"); // a dip south-west
            server.runCommand("tp @p " + px + ".9 " + Y + " " + pz + ".5");
            context.waitFor(client -> client.player.onGround() && countItem(client, "cobblestone") == 12
                && client.player.blockPosition().getX() == px, 200);
            double off = context.computeOnClient(client -> Math.hypot(client.player.getX() - (px + 0.5), client.player.getZ() - (pz + 0.5)));
            JsonObject params = new JsonObject();
            params.addProperty("blocks", 10);
            JsonArray scaffold = new JsonArray();
            scaffold.add("cobblestone");
            params.add("scaffold_blocks", scaffold);
            JsonObject terminal = body.command("pillarUp", params, 1200);
            int feetY = context.computeOnClient(client -> client.player.blockPosition().getY());
            String where = context.computeOnClient(client -> Math.round(client.player.getX() * 100) / 100.0 + ","
                + Math.round(client.player.getY() * 100) / 100.0 + "," + Math.round(client.player.getZ() * 100) / 100.0);
            int placed = 0;
            for (int i = 0; i < 10; i++) {
                if ("cobblestone".equals(block(server, new BlockPos(px, Y + i, pz)))) placed++;
            }
            String summary = "start_off_centre=" + Math.round(off * 100) / 100.0 + " status=" + terminal.get("status")
                + " reason=" + terminal.get("reason") + " feet_y=" + feetY + " (start " + Y + ") column_blocks=" + placed + " at=" + where;
            check("completed".equals(terminal.get("status").getAsString()) && feetY == Y + 10 && placed == 10,
                "pillar from off centre: " + summary);
            System.out.println("MINEBOT_PROTECTION PASS pillarFromOffCentre " + summary);
        } finally {
            server.runCommand(fill(px - 2, Y, pz - 2, px + 2, Y + 14, pz + 2, "air"));
            arena(server);
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
            context.waitFor(client -> client.player.onGround(), 200);
        }
    }

    /** A normal use opens the support's menu instead of putting the first block down. */
    private static void pillarFromTable(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:cobblestone 3");
        BlockPos table = new BlockPos(X + 4, Y, Z + 4);
        server.runCommand("setblock " + table.getX() + " " + Y + " " + table.getZ() + " minecraft:crafting_table");
        standAt(context, server, table.above());
        context.waitFor(c -> countItem(c, "cobblestone") == 3, 100);
        JsonObject params = new JsonObject();
        params.addProperty("blocks", 3);
        JsonArray blocks = new JsonArray();
        blocks.add("cobblestone");
        params.add("scaffold_blocks", blocks);
        JsonObject result = body.command("pillarUp", params, 400);
        check("completed".equals(result.get("status").getAsString())
            && "crafting_table".equals(block(server, table)) && feet(context).equals(table.above(4))
            && context.computeOnClient(c -> c.player.containerMenu == c.player.inventoryMenu),
            "pillar from a table " + ended(result) + " menu=" + result.get("menu") + " " + result.get("pillar"));
        for (int i = 1; i <= 3; i++) check("cobblestone".equals(block(server, table.above(i))), "missing block " + i);
        System.out.println("MINEBOT_PROTECTION PASS pillarFromTable blocks=3 menu=" + result.get("menu"));
    }

    private static void pillarUpRaisesThreeBlocks(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:cobblestone 3");
        server.runCommand("difficulty easy");
        server.runCommand("summon minecraft:zombie " + (X + 4) + ".5 " + Y + " " + (Z + 4) + ".5 {PersistenceRequired:1b}");
        server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "cobblestone") == 3, 200);
        int px = context.computeOnClient(client -> client.player.blockPosition().getX());
        int py = context.computeOnClient(client -> client.player.blockPosition().getY());
        int pz = context.computeOnClient(client -> client.player.blockPosition().getZ());
        // Same native controller that pillar_up dispatches on the real client.
        JsonObject params = new JsonObject();
        params.addProperty("blocks", 3);
        JsonArray scaffold = new JsonArray();
        scaffold.add("cobblestone");
        params.add("scaffold_blocks", scaffold);
        JsonObject terminal = body.command("pillarUp", params, 600);
        check("completed".equals(terminal.get("status").getAsString()), "pillarUp ended " + terminal);
        for (int i = 0; i < 3; i++) {
            BlockPos pillar = new BlockPos(px, py + i, pz);
            check("cobblestone".equals(block(server, pillar)), "server did not confirm pillar block at " + pillar);
        }
        server.runCommand("gamerule minecraft:natural_health_regeneration false");
        float before = context.computeOnClient(client -> client.player.getHealth());
        context.waitTicks(100);
        float after = context.computeOnClient(client -> client.player.getHealth());
        check(context.computeOnClient(client -> client.player.blockPosition().getY()) == py + 3,
            "Body feet did not rise three blocks");
        check(before == after, "adjacent zombie changed health from " + before + " to " + after);
        server.runCommand("fill " + px + " " + py + " " + pz + " " + px + " " + (py + 2) + " " + pz + " minecraft:air");
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("time set day");
        server.runCommand("gamerule minecraft:natural_health_regeneration true");
        server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        context.waitFor(client -> client.player.getHealth() == 20, 200);
        System.out.println("MINEBOT_PROTECTION PASS pillarUpRaisesThreeBlocks blocks=3 zombie_hits=0");
    }

    /** B11: a walk that cannot be routed says so, with what the Body stands in and may change. */
    /** A spider under a one-block overhang had its
     * eyes behind stone and its body in view; the Body stood beside it
     * without a swing. A player hits the part it sees, and stops
     * and says so when it sees none. */
    private static void engageSight(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:stone_pickaxe");
        server.runCommand("item replace entity @p hotbar.3 with minecraft:iron_sword");
        context.waitFor(client -> countItem(client, "iron_sword") == 1, 200);
        body.primitive("selectItem", params("item", "stone_pickaxe"));
        server.runCommand("difficulty easy");
        int sx = X + 4, sz = Z + 4;
        server.runCommand("setblock " + sx + " " + (Y + 1) + " " + sz + " minecraft:stone");
        server.runCommand("summon minecraft:spider " + sx + ".5 " + Y + " " + sz + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
        server.runCommand("tp @p " + sx + ".5 " + Y + " " + (sz + 1) + ".7 0 0");
        context.waitFor(client -> client.player.onGround() && !client.level.getEntities(client.player,
            client.player.getBoundingBox().inflate(8), entity -> entity.getType() == net.minecraft.world.entity.EntityType.SPIDER).isEmpty(), 200);
        JsonObject fight = new JsonObject();
        fight.addProperty("target_type", "spider");
        fight.addProperty("attack_range", 2.0);
        fight.addProperty("disengage_health", 0);
        JsonObject terminal = body.command("engageEntity", fight, 400);
        server.runCommand("kill @e[type=!player]");
        server.runCommand("setblock " + sx + " " + (Y + 1) + " " + sz + " minecraft:air");
        check("killed".equals(terminal.get("reason").getAsString()) && terminal.get("attacks").getAsInt() > 0,
            "the spider under an overhang, its body in view: " + terminal);
        System.out.println("MINEBOT_ENGAGE PASS partly seen " + terminal.get("reason") + " attacks " + terminal.get("attacks"));

        int zx = X + 8, zz = Z + 4;
        server.runCommand(fill(zx - 1, Y - 1, zz - 1, zx + 1, Y + 2, zz + 1, "bedrock"));
        server.runCommand(fill(zx, Y, zz, zx, Y + 1, zz, "air"));
        server.runCommand("summon minecraft:zombie " + zx + ".5 " + Y + " " + zz + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
        server.runCommand("tp @p " + zx + ".5 " + Y + " " + (zz + 2) + ".4 180 0");
        context.waitFor(client -> client.player.onGround() && !client.level.getEntities(client.player,
            client.player.getBoundingBox().inflate(8), entity -> entity.getType() == net.minecraft.world.entity.EntityType.ZOMBIE).isEmpty(), 200);
        fight.addProperty("target_type", "zombie");
        long started = System.nanoTime();
        terminal = body.command("engageEntity", fight, 400);
        double seconds = (System.nanoTime() - started) / 1e9;
        server.runCommand("kill @e[type=!player]");
        server.runCommand(fill(zx - 1, Y - 1, zz - 1, zx + 1, Y + 2, zz + 1, "air"));
        server.runCommand(fill(zx - 1, Y - 1, zz - 1, zx + 1, Y - 1, zz + 1, "stone"));
        server.runCommand("difficulty peaceful");
        check("no_line_of_sight".equals(terminal.get("reason").getAsString()) && seconds < 8.0,
            "the zombie sealed in bedrock, after " + seconds + " s: " + terminal);
        check(terminal.has("sight_blocked_by") && terminal.has("target_distance"), "no facts on what is in the way: " + terminal);
        System.out.println("MINEBOT_ENGAGE PASS sealed in " + String.format("%.1f", seconds) + " s " + terminal.get("sight_blocked_by")
            + " distance " + terminal.get("target_distance"));
    }

    /** Combat boundaries:
     * what zombies cost. Easy, an iron sword, no armour, no natural
     * regeneration, at night so nothing burns, in a walled arena. Scenes:
     * single (one zombie walks up), pair (two at once), close (one already at
     * arm's length: the reflex answered late), tunnel (a 1-wide, 2-high
     * corridor), baby (a baby zombie). The Body fights as the reflex layer
     * asks (disengage 0), call after call until no zombie is left. Prints
     * health lost per trial; MINEBOT_ENGAGE_STYLES compares ways of fighting. */
    private static void engageTrade(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        String[] scenes = System.getenv().getOrDefault("MINEBOT_TRADE_SCENES", "single,pair,close,tunnel,baby").split(",");
        StringBuilder summary = new StringBuilder();
        for (String scene : scenes) {
            for (String style : System.getenv().getOrDefault("MINEBOT_ENGAGE_STYLES", "stand,kite").split(",")) {
                summary.append(engageTradeScene(context, server, body, scene.trim(), style.trim())).append(' ');
            }
        }
        System.out.println("MINEBOT_TRADE TABLE " + summary);
    }

    private static String engageTradeScene(ClientGameTestContext context, TestServerContext server, BodyIpc body,
                                           String scene, String style) {
        int trials = Integer.parseInt(System.getenv().getOrDefault("MINEBOT_TRADE_TRIALS", "4"));
        // The kind fought, extra NBT for it and what it holds (empty: an empty hand), zombies by default.
        String mob = System.getenv().getOrDefault("MINEBOT_TRADE_MOB", "zombie");
        String extra = System.getenv().getOrDefault("MINEBOT_TRADE_NBT", "");
        String hand = System.getenv().getOrDefault("MINEBOT_TRADE_HAND", "");
        java.util.function.Predicate<net.minecraft.world.entity.Entity> isMob =
            entity -> mob.equals(BuiltInRegistries.ENTITY_TYPE.getKey(entity.getType()).getPath());
        server.runCommand("gamerule minecraft:natural_health_regeneration false");
        server.runCommand("time set 18000");
        server.runCommand("difficulty easy");
        double total = 0.0;
        int cleared = 0;
        try {
            for (int i = 0; i < trials; i++) {
                // The last trial's mob stays on the client while it dies: wait it out. A slime
                // killed splits, so the kill goes on until none is left.
                for (int pass = 0; pass < 10 && !context.computeOnClient(client -> client.level.getEntities(client.player,
                        client.player.getBoundingBox().inflate(24), entity -> isMob.test(entity)).isEmpty()) || pass == 0; pass++) {
                    server.runCommand("kill @e[type=!player]");
                    context.waitTicks(30);
                }
                context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
                    entity -> isMob.test(entity)).isEmpty(), 200);
                arena(server);
                // Walled: a knocked-back zombie fell off the open arena and was "lost".
                server.runCommand(fill(X - 6, Y, Z - 6, X + 14, Y + 2, Z - 6, "glass"));
                server.runCommand(fill(X - 6, Y, Z + 12, X + 14, Y + 2, Z + 12, "glass"));
                server.runCommand(fill(X - 6, Y, Z - 6, X - 6, Y + 2, Z + 12, "glass"));
                server.runCommand(fill(X + 14, Y, Z - 6, X + 14, Y + 2, Z + 12, "glass"));
                int px = X + 4;
                double pz = Z + 1.5;
                if (scene.equals("tunnel")) {
                    server.runCommand(fill(px - 1, Y, Z - 5, px + 1, Y + 2, Z + 11, "stone"));
                    server.runCommand(fill(px, Y, Z - 4, px, Y + 1, Z + 10, "air"));
                }
                server.runCommand("clear @p");
                server.runCommand("item replace entity @p hotbar.0 with minecraft:iron_sword");
                server.runCommand("effect clear @p");
                server.runCommand("effect give @p minecraft:instant_health 1 10 true");
                server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + " 0 0");
                context.waitFor(client -> countItem(client, "iron_sword") == 1 && client.player.getHealth() >= 20.0f
                    && client.player.onGround(), 200);
                String tag = " {PersistenceRequired:1b,CanPickUpLoot:0b,IsBaby:" + (scene.equals("baby") ? "1b" : "0b")
                    + (extra.isEmpty() ? "" : "," + extra) + "}";
                if (scene.equals("close")) {
                    server.runCommand("summon minecraft:" + mob + " " + px + ".5 " + Y + " " + (pz + 1.3) + tag);
                } else if (scene.equals("pair")) {
                    server.runCommand("summon minecraft:" + mob + " " + (px - 2) + ".5 " + Y + " " + (pz + 7) + tag);
                    server.runCommand("summon minecraft:" + mob + " " + (px + 3) + ".5 " + Y + " " + (pz + 8) + tag);
                } else {
                    server.runCommand("summon minecraft:" + mob + " " + px + ".5 " + Y + " " + (pz + 8) + tag);
                }
                for (String slot : new String[] {"weapon.mainhand", "weapon.offhand", "armor.head", "armor.chest", "armor.legs", "armor.feet"}) {
                    server.runCommand("item replace entity @e[type=" + mob + "] " + slot + " with minecraft:"
                        + (slot.equals("weapon.mainhand") && !hand.isEmpty() ? hand : "air"));
                }
                int expected = scene.equals("pair") ? 2 : 1;
                context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
                    entity -> isMob.test(entity) && entity.isAlive()).size() >= expected, 200);
                float before = context.computeOnClient(client -> client.player.getHealth());
                long started = System.nanoTime();
                int calls = 0, attacks = 0;
                String last = "";
                while (calls < 6 && context.computeOnClient(client -> !client.level.getEntities(client.player,
                        client.player.getBoundingBox().inflate(20), entity -> isMob.test(entity)
                        && entity.isAlive()).isEmpty())) {
                    JsonObject fight = new JsonObject();
                    fight.addProperty("target_type", mob);
                    fight.addProperty("disengage_health", 0);
                    // "stand:2" = style stand, attack_range 2 (what the reflex layer passed live).
                    String[] parts = style.split(":");
                    fight.addProperty("style", parts[0]);
                    if (parts.length > 1) fight.addProperty("attack_range", Double.parseDouble(parts[1]));
                    JsonObject terminal = body.command("engageEntity", fight, 900);
                    calls++;
                    attacks += terminal.get("attacks").getAsInt();
                    last = terminal.get("reason").getAsString();
                    if (context.computeOnClient(client -> client.player.getHealth() <= 0.0f || client.player.isDeadOrDying())) break;
                    context.waitTicks(5);
                }
                double seconds = (System.nanoTime() - started) / 1e9;
                float after = context.computeOnClient(client -> client.player.getHealth());
                boolean left = context.computeOnClient(client -> client.level.getEntities(client.player,
                    client.player.getBoundingBox().inflate(20), entity -> isMob.test(entity)
                    && entity.isAlive()).isEmpty());
                total += before - after;
                if (left) cleared++;
                System.out.println("MINEBOT_TRADE scene=" + scene + " style=" + style + " trial=" + i
                    + " lost=" + String.format("%.1f", before - after) + " secs=" + String.format("%.1f", seconds)
                    + " calls=" + calls + " attacks=" + attacks + " last=" + last + " cleared=" + left);
                if (after <= 0.0f) {
                    context.waitTicks(40);
                    server.runCommand("kill @e[type=!player]");
                    // Back on its feet for the next trial, as a player presses respawn.
                    context.runOnClient(client -> {
                        if (client.player != null && client.player.isDeadOrDying()) client.player.respawn();
                    });
                    context.waitFor(client -> client.player != null && client.player.isAlive() && !client.player.isDeadOrDying(), 400);
                    context.runOnClient(client -> client.setScreen(null));
                }
            }
        } finally {
            server.runCommand("kill @e[type=!player]");
            arena(server);
            server.runCommand("gamerule minecraft:natural_health_regeneration true");
            server.runCommand("effect give @p minecraft:instant_health 1 10 true");
            server.runCommand("time set day");
            server.runCommand("difficulty peaceful");
        }
        String line = scene + "/" + style + "=" + String.format("%.2f", total / trials) + "(" + cleared + "/" + trials + ")";
        System.out.println("MINEBOT_TRADE SUMMARY " + line);
        return line;
    }

    private static void noRouteSaysWhy(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:cobblestone 7");
        // Bedrock all round, the floor too: nothing a walk breaks or places opens a way.
        server.runCommand(fill(X + 1, Y - 1, Z + 1, X + 3, Y + 2, Z + 3, "bedrock"));
        server.runCommand(fill(X + 2, Y, Z + 2, X + 2, Y + 1, Z + 2, "air"));
        server.runCommand("tp @p " + (X + 2) + ".5 " + Y + " " + (Z + 2) + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "cobblestone") == 7, 200);
        try {
            JsonObject terminal = body.awaitCommand(
                body.startObjective("goto:" + (X + 10) + ":" + Y + ":" + (Z + 2), 400), 400);
            check(terminal.has("status") && "failed".equals(terminal.get("status").getAsString()), "sealed walk ended " + terminal);
            check("no_route_found".equals(terminal.get("reason").getAsString()), "sealed walk gave reason " + terminal.get("reason"));
            check(terminal.has("route"), "failed walk has no route facts " + terminal);
            JsonObject route = terminal.getAsJsonObject("route");
            check(!route.get("route_found").getAsBoolean(), "sealed walk claims a route " + route);
            check(route.get("placeable_blocks").getAsInt() == 7, "route facts miscount blocks " + route);
            System.out.println("MINEBOT_ROUTE PASS noRouteSaysWhy " + route);
        } finally {
            server.runCommand(fill(X + 1, Y - 1, Z + 1, X + 3, Y + 3, Z + 3, "air"));
            arena(server);
        }
    }

    /** The arrival platform was cut into the underside of
     * the island's edge, end stone above and to the west, open air below. With no
     * pickaxe in the kit, walks west found no route. With a pickaxe the Body
     * tunnels there; without one the walk ends saying it found no route. */
    private static void endArrivalTunnel(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int bx = X + 8, by = Y + 12, bz = Z + 24;
        String box = fill(bx - 17, by, bz - 4, bx + 3, by + 8, bz + 4, "end_stone");
        String goal = "goto:" + (bx - 15) + ":" + (by + 1) + ":" + bz;
        try {
            for (boolean pickaxe : new boolean[] {true, false}) {
                server.runCommand(box);
                server.runCommand(fill(bx - 2, by + 1, bz - 2, bx + 2, by + 3, bz + 2, "air"));
                server.runCommand(fill(bx - 2, by, bz - 2, bx + 2, by, bz + 2, "obsidian"));
                server.runCommand("clear @p");
                if (pickaxe) server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
                server.runCommand("give @p minecraft:cobblestone 64");
                server.runCommand("tp @p " + bx + ".5 " + (by + 1) + " " + bz + ".5");
                context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getY() == by + 1
                    && countItem(client, "cobblestone") == 64, 200);
                JsonObject terminal = body.awaitCommand(body.startObjective(goal, 2400), 2400);
                BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
                String reason = terminal.get("reason").getAsString();
                if (pickaxe) {
                    check("completed".equals(terminal.get("status").getAsString())
                        && Math.abs(at.getX() - (bx - 15)) <= 1 && Math.abs(at.getZ() - bz) <= 1,
                        "with a pickaxe the tunnel walk ended " + terminal.get("status") + " " + reason + " at " + at
                        + ", path events " + terminal.get("path_events"));
                } else if ("failed".equals(terminal.get("status").getAsString()) && terminal.has("route")
                        && !terminal.getAsJsonObject("route").get("route_found").getAsBoolean()) {
                    check("no_route_found".equals(reason), "a walk with no route gave reason " + reason);
                }
                System.out.println("MINEBOT_ROUTE PASS endArrivalTunnel pickaxe=" + pickaxe + " status="
                    + terminal.get("status") + " reason=" + reason + " at=" + at + " route=" + terminal.get("route"));
            }
        } finally {
            server.runCommand(fill(bx - 17, by, bz - 4, bx + 3, by + 8, bz + 4, "air"));
        }
    }

    private static void waypointAndShelter(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        server.runCommand("tp @p 0.5 " + Y + " 0.5");
        context.waitFor(c -> c.player.blockPosition().equals(new BlockPos(0, Y, 0)) && c.player.onGround(), 160);
        boolean[] crouched = {false};
        String flat = body.startObjective("walk:near:9:" + Y + ":0:2", 160);
        JsonObject walk = body.terminal(flat, 200, () -> {
            if (context.computeOnClient(c -> c.options.keyShift.isDown())) crouched[0] = true;
        });
        check("completed".equals(walk.get("status").getAsString()) && !crouched[0], "flat waypoint " + ended(walk));
        // The first acceptable cell borders a pit. The next one has room on every side.
        server.runCommand("setblock 10 " + (Y - 1) + " 1 air");
        server.runCommand(fill(10, Y - 8, 1, 10, Y - 2, 1, "air"));
        context.waitTicks(5);
        JsonObject broad = body.awaitCommand(body.startObjective("walk:near:12:" + Y + ":0:2", 160), 200);
        check("completed".equals(broad.get("status").getAsString())
            && context.computeOnClient(c -> c.player.blockPosition().getX() >= 12), "stopped on rim " + ended(broad));
        JsonObject exact = body.awaitCommand(body.startObjective("walk:near:10:" + Y + ":0:0", 160), 200);
        check("completed".equals(exact.get("status").getAsString())
            && context.computeOnClient(c -> c.player.blockPosition().equals(new BlockPos(10, Y, 0))), ended(exact));
        shelterScene(context, server, 32);
        BlockPos torch = SHELTER_CENTER.west();
        server.runCommand(fill(1, Y - 8, 2, 5, Y - 1, 6, "air"));
        server.runCommand(fill(1, Y - 1, 4, 3, Y - 1, 4, "stone"));
        server.runCommand("setblock 2 " + Y + " 4 torch");
        context.waitFor(c -> c.level.getBlockState(torch).is(net.minecraft.world.level.block.Blocks.TORCH)
            && c.level.getBlockState(SHELTER_CENTER.north().below()).isAir(), 80);
        // An irreplaceable head wall makes the site fail before any edit.
        server.runCommand("setblock 4 " + (Y + 1) + " 4 chest");
        context.waitFor(c -> c.level.getBlockState(SHELTER_CENTER.east().above()).hasBlockEntity(), 80);
        JsonObject seal = body.command("shelterInPlace", new JsonObject(), 240);
        check("shelter_unsealable".equals(seal.get("reason").getAsString())
            && "torch".equals(block(server, torch)) && "air".equals(block(server, torch.above()))
            && context.computeOnClient(c -> countItem(c, "cobblestone") == 32), "bridge changed " + ended(seal));
        server.runCommand("setblock 4 " + (Y + 1) + " 4 air");
        context.waitFor(c -> c.level.getBlockState(SHELTER_CENTER.east().above()).isAir(), 80);
        String building = body.startCommand("shelterInPlace", new JsonObject(), 600);
        context.waitFor(c -> countItem(c, "cobblestone") < 28, 300);
        body.cancel(building);
        body.awaitCommand(building, 80);
        check("torch".equals(block(server, torch)) && "air".equals(block(server, torch.above())),
            "interrupted shelter sealed its only exit");
        shelterScene(context, server, 32);
        JsonObject normal = body.command("shelterInPlace", new JsonObject(), 600);
        check("shelter_sealed".equals(normal.get("reason").getAsString()), "flat seal " + ended(normal));
    }

    private static void walkLimits(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("tp @p 0.5 " + Y + " 0.5");
        context.waitFor(c -> c.player.blockPosition().equals(new BlockPos(0, Y, 0)) && c.player.onGround(), 160);
        var settings = BaritoneAPI.getSettings();
        int original = settings.maxFallHeightNoWater.value;
        boolean bucket = settings.allowWaterBucketFall.value;
        int water = settings.maxWaterDropDepth.value;
        JsonObject limited = new JsonObject();
        JsonObject nav = new JsonObject();
        nav.addProperty("max_fall", 1);
        limited.add("navigation", nav);
        String floating = "walk:near:5:" + (Y + 1) + ":0:";
        JsonObject miss = body.awaitCommand(body.startObjective(floating + "0", 80, limited), 80);
        check("target_not_standable".equals(miss.get("reason").getAsString())
            && miss.getAsJsonArray("standable_feet").get(1).getAsInt() == Y
            && miss.getAsJsonObject("navigation").get("path_calculations").getAsInt() == 0, ended(miss));
        check(settings.maxFallHeightNoWater.value == original, "failed walk leaked its drop limit");
        JsonObject near = body.awaitCommand(body.startObjective(floating + "1", 120, limited), 120);
        check("completed".equals(near.get("status").getAsString()), ended(near));
        String cancelled = body.startObjective("walk:near:14:" + Y + ":0:0", 160, limited);
        context.waitFor(c -> settings.maxFallHeightNoWater.value == 1, 40);
        body.cancel(cancelled);
        body.awaitCommand(cancelled, 80);
        check(settings.maxFallHeightNoWater.value == original && settings.allowWaterBucketFall.value == bucket
            && settings.maxWaterDropDepth.value == water, "cancelled walk leaked settings");
        server.runCommand("setblock 8 " + (Y + 1) + " 0 stone");
        context.waitTicks(5);
        JsonObject ceiling = body.awaitCommand(body.startObjective("walk:near:8:" + Y + ":0:0", 80), 80);
        check("head_blocked".equals(ceiling.get("target_obstruction").getAsString()), ended(ceiling));
        // A two-high island has no route down under a one-block cap.
        server.runCommand(fill(2, Y, 2, 6, Y + 1, 6, "stone"));
        server.runCommand("tp @p 4.5 " + (Y + 2) + " 4.5");
        context.waitFor(c -> c.player.blockPosition().equals(new BlockPos(4, Y + 2, 4)) && c.player.onGround(), 160);
        String goal = "walk:near:10:" + Y + ":4:0";
        String id = body.startObjective(goal, 80, limited);
        JsonObject blocked = body.terminal(id, 130, () ->
            check(context.computeOnClient(c -> c.player.getY() >= Y + 2), "fell two blocks despite max_fall=1"));
        check(!"completed".equals(blocked.get("status").getAsString()), ended(blocked));
        check(settings.maxFallHeightNoWater.value == original && settings.allowWaterBucketFall.value == bucket
            && settings.maxWaterDropDepth.value == water, "walk settings leaked");
        JsonObject down = body.awaitCommand(body.startObjective(goal, 180), 180);
        check("completed".equals(down.get("status").getAsString()), ended(down));
        server.runCommand("setblock 10 " + Y + " 8 stone");
        server.runCommand("tp @p 10.5 " + (Y + 1) + " 8.5");
        context.waitFor(c -> c.player.blockPosition().equals(new BlockPos(10, Y + 1, 8)) && c.player.onGround(), 160);
        JsonObject step = body.awaitCommand(body.startObjective("walk:near:12:" + Y + ":8:0", 120, limited), 120);
        check("completed".equals(step.get("status").getAsString()), ended(step));
        check(settings.maxFallHeightNoWater.value == original, "completed walk leaked settings");
        waypointAndShelter(context, server, body);
        System.out.println("MINEBOT_WALK PASS walkLimits " + ended(blocked) + " then " + ended(down));
    }

    /** look_down: endermen anger at a
     * crosshair on their head. Three stand at eye height 22-30 blocks ahead in
     * the line of a walk. Walking there with look_down keeps the pitch the
     * server sees down and all three calm; the same walk without it is
     * reported as it happens. A walk with look_down through a wall still
     * breaks its way and arrives: the aim for breaking is not held down. */
    /** A walk goes around a cloud on the ground, not through it. */
    // Focus stays on the named mob. A passive flanker must not
    // pin the approach. Then check both contracts at a slit just outside sword reach.
    private static void guardedMelee(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty easy");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("clear @p");
        server.runCommand("give @p diamond_sword");
        server.runCommand("item replace entity @p weapon.offhand with shield");
        server.runCommand("tp @p 3.5 120 4.5");
        String mob = " {NoAI:1b,Health:2f,PersistenceRequired:1b}";
        server.runCommand("summon blaze 8.5 120 4.5" + mob);
        String id = waitForKind(context, "blaze");
        server.runCommand("summon blaze 3.5 120 7.0" + mob);
        context.waitTicks(10);
        JsonObject fight = params("target_id", id);
        fight.addProperty("focus_target", true);
        fight.addProperty("sweep", false);
        fight.addProperty("style", "fight");
        boolean[] advanced = {false};
        JsonObject end = body.terminal(body.startCommand("engageEntity", fight, 120), 150, () -> {
            if (context.computeOnClient(c -> !c.player.isUsingItem() && c.player.getX() > 3.65)) advanced[0] = true;
        });
        check(advanced[0] && "killed".equals(end.get("reason").getAsString()) && goneOnServer(server, id),
            "Guarded approach: " + ended(end) + " " + end.get("step_ticks"));
        System.out.println("MINEBOT_FIGHT PASS guarded approach " + end.get("step_ticks"));
        server.runCommand("kill @e[type=!player]");
        server.runCommand("tp @p 3.5 120 4.5");
        server.runCommand("setblock 4 120 4 stone");
        context.waitTicks(26);
        server.runCommand("summon blaze 6.94 120 4.5" + mob);
        fight.addProperty("target_id", waitForKind(context, "blaze"));
        fight.addProperty("hold_position", true);
        JsonObject held = body.command("engageEntity", fight, 32);
        check(held.get("attacks").getAsInt() == 0 && held.has("target_distance")
            && Math.abs(held.get("target_distance").getAsDouble() - 3.14) < .02
            && context.computeOnClient(c -> Math.abs(c.player.getX() - 3.5) < .01), "fixed stand " + held);
        fight.remove("hold_position");
        fight.addProperty("stay_in_cell", true);
        server.runCommand("setblock 4 121 4 stone");
        context.waitTicks(4);
        String blocked = body.startCommand("engageEntity", fight, 44);
        context.waitTicks(26);
        JsonObject progress = body.state().getAsJsonObject("combat_progress");
        check(progress != null && progress.has("strike_state") && progress.get("strike_state").getAsString().equals("occluded")
            && progress.get("unreachable_ticks").getAsInt() >= 20 && progress.has("sight_blocked_by"),
            "missing live obstruction " + progress);
        JsonObject blind = body.terminal(blocked, 60, () -> {});
        check(blind.has("sight_blocked_by") && blind.get("attacks").getAsInt() == 0
            && context.computeOnClient(c -> Math.abs(c.player.getX() - 3.5) < .01), "closed slit " + ended(blind));
        server.runCommand("setblock 4 121 4 air");
        context.waitTicks(4);
        JsonObject strike = body.terminal(body.startCommand("engageEntity", fight, 80), 100, () ->
            check(context.computeOnClient(c -> c.player.blockPosition().equals(new BlockPos(3, 120, 4))), "left firing cell"));
        check("killed".equals(strike.get("reason").getAsString()), "slit " + strike);
        System.out.println("MINEBOT_FIGHT PASS slit " + held.get("target_distance") + " " + strike.get("step_ticks"));

        // A staggered volley with an actual frontal impact and oblique
        // fireballs. Require movement during blocking and a server kill.
        server.runCommand("setblock 4 120 4 air");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("tp @p 3.5 120 4.5");
        context.waitTicks(26);
        server.runCommand("summon blaze 11.5 120 4.5" + mob);
        String mark = waitForKind(context, "blaze");
        // A projectile from behind must take precedence over a static mark.
        for (String kind : new String[]{"raiseShield", "engageEntity"}) {
            JsonObject guard = params("target_uuid", mark);
            guard.addProperty("duration_ticks", 46);
            guard.addProperty("stay_in_cell", true);
            guard.addProperty("sweep", false);
            String action = body.startCommand(kind, guard, 50);
            context.waitTicks(12);
            check(context.computeOnClient(c -> c.player.isBlocking() && c.player.getLookAngle().x > .8),
                "did not face the named target before contact " + kind);
            server.runCommand("summon small_fireball -2.5 121 4.5 {Motion:[0.1d,0.0d,0.0d],acceleration_power:0.1d}");
            context.waitTicks(25);
            check(context.computeOnClient(c -> !c.player.isOnFire() && c.player.getLookAngle().x > .8
                && c.player.blockPosition().equals(new BlockPos(3, 120, 4))), "failed to resume " + kind);
            JsonObject result = body.terminal(action, 75, () -> {});
            check(result.has("hits_blocked") && result.get("hits_blocked").getAsInt() == 1,
                "missed rear projectile " + kind + " " + ended(result));
            System.out.println("MINEBOT_FIGHT PASS rear projectile " + kind);
        }
        fight.remove("stay_in_cell");
        fight.addProperty("target_id", mark);
        server.runCommand("summon small_fireball 9.5 121 4.5 {Motion:[-0.1d,0.0d,0.0d],acceleration_power:0.1d}");
        int[] sent = {0};
        boolean[] walked = {false};
        JsonObject volley = body.terminal(body.startCommand("engageEntity", fight, 140), 170, () -> {
            if (context.computeOnClient(c -> c.player.isBlocking() && c.player.getX() > 3.72)) walked[0] = true;
            if (sent[0] < 4 && context.computeOnClient(c -> c.player.isUsingItem())) {
                int side = sent[0]++ % 2 == 0 ? 1 : -1;
                server.runCommand("summon small_fireball 9.5 121 " + (4.5 + side * 2)
                    + " {Motion:[-0.09d,0.0d," + (-side * .03) + "d],acceleration_power:0.1d}");
            }
        });
        check(walked[0] && sent[0] == 4 && volley.has("hits_blocked") && volley.get("hits_blocked").getAsInt() > 0
            && goneOnServer(server, mark) && "killed".equals(volley.get("reason").getAsString())
            && !context.computeOnClient(c -> c.player.isOnFire()), "volley " + volley);
        System.out.println("MINEBOT_FIGHT PASS volley " + volley.get("step_ticks") + " blocked=" + volley.get("hits_blocked"));
    }

    private static void stationaryFight(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        server.runCommand("difficulty easy");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:diamond_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:shield");
        int x = X + 3, z = Z + 4;
        server.runCommand("tp @p " + x + ".5 " + Y + " " + z + ".5");
        server.runCommand("summon minecraft:spider " + (x + 7) + ".5 " + Y + " " + z + ".5 {NoAI:1b,Health:2f,PersistenceRequired:1b}");
        BlockPos origin = new BlockPos(x, Y, z);
        context.waitFor(client -> origin.equals(client.player.blockPosition()) && client.player.onGround()
            && !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(10),
                e -> e.getType() == net.minecraft.world.entity.EntityType.SPIDER).isEmpty(), 160);
        JsonObject fight = params("target_type", "spider");
        fight.addProperty("hold_position", true);
        fight.addProperty("style", "fight");
        fight.addProperty("timeout_ticks", 130);
        String action = body.startCommand("engageEntity", fight, 160);
        context.waitTicks(30);
        check(context.computeOnClient(c -> origin.equals(c.player.blockPosition())), "pursued a distant target");
        server.runCommand("tp @e[type=spider] " + (x + 2) + ".5 " + Y + " " + z + ".5");
        JsonObject end = body.terminal(action, 180, () ->
            check(context.computeOnClient(c -> origin.equals(c.player.blockPosition())), "left the stand during melee"));
        check("killed".equals(end.get("reason").getAsString()) && end.get("attacks").getAsInt() > 0, ended(end));
        System.out.println("MINEBOT_FIGHT PASS stationaryFight " + ended(end));
    }

    /**
     * The walk to a use may clear a step's worth of blocks, never dig down to
     * a target it cannot walk to: a pocket six blocks under the feet is refused
     * before a block breaks, naming the blocks. A two-block wall is cleared.
     * A wall over budget is bypassed when a longer route is available.
     */
    private static void approachDigAllowance(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int z = Z + 24, x0 = X, x1 = X + 24;
        server.runCommand("forceload add " + (x0 - 4) + " " + (z - 8) + " " + (x1 + 4) + " " + (z + 8));
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!player]");
        server.runCommand(fill(x0, Y - 10, z - 3, x1, Y + 4, z + 3, "stone"));
        server.runCommand(fill(x0, Y, z - 3, X + 4, Y + 4, z + 3, "air"));
        server.runCommand(fill(X + 2, Y - 7, z, X + 2, Y - 6, z, "air"));
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:iron_pickaxe");
        server.runCommand("tp @p " + (X + 2) + ".5 " + Y + " " + z + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == X + 2
            && client.player.blockPosition().getZ() == z, 200);
        JsonObject extra = new JsonObject();
        JsonObject navigation = new JsonObject();
        navigation.addProperty("max_dig", 2);
        extra.add("navigation", navigation);
        String id = body.startObjective("near:" + (X + 2) + ":" + (Y - 7) + ":" + z + ":0", 400, extra);
        JsonObject terminal = body.terminal(id, 440, () -> {});
        BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
        boolean intact = server.computeOnServer(sv -> sv.overworld().getBlockState(new BlockPos(X + 2, Y - 1, z)).is(
            net.minecraft.world.level.block.Blocks.STONE));
        JsonObject dig = terminal.has("navigation") && terminal.getAsJsonObject("navigation").has("dig_needed")
            ? terminal.getAsJsonObject("navigation").getAsJsonObject("dig_needed") : null;
        String summary = "status=" + terminal.get("status") + " reason=" + terminal.get("reason") + " at=" + at + " dig=" + dig;
        check("dig_needed".equals(terminal.has("reason") ? terminal.get("reason").getAsString() : ""), "deep approach was not refused: " + summary);
        check(dig != null && dig.get("count").getAsInt() > 2 && dig.getAsJsonArray("cells").size() > 2, "no dig fact: " + summary);
        check(at.getY() == Y && intact, "the refused approach dug anyway: " + summary);
        System.out.println("MINEBOT_DIG PASS refused " + summary);

        // A corridor two high, closed by a wall of two blocks: within the allowance.
        int cz = z, c0 = X + 10, c1 = X + 20;
        server.runCommand(fill(c0, Y, cz, c1, Y + 1, cz, "air"));
        server.runCommand(fill(X + 15, Y, cz, X + 15, Y + 1, cz, "stone"));
        server.runCommand("tp @p " + (c0 + 1) + ".5 " + Y + " " + cz + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == c0 + 1, 200);
        String through = body.startObjective("near:" + (c1 - 1) + ":" + Y + ":" + cz + ":0", 600, extra);
        JsonObject walked = body.terminal(through, 640, () -> {});
        BlockPos end = context.computeOnClient(client -> client.player.blockPosition());
        String after = "status=" + walked.get("status") + " reason=" + walked.get("reason") + " at=" + end;
        check(end.getX() == c1 - 1 && end.getZ() == cz, "the two-block wall was not cleared: " + after);
        System.out.println("MINEBOT_DIG PASS cleared " + after);

        int d0 = X + 30, d1 = X + 39, dz = z - 12;
        server.runCommand("forceload add " + (d0 - 1) + " " + (dz - 1) + " " + (d1 + 1) + " " + (dz + 11));
        server.runCommand(fill(d0 - 1, Y - 1, dz - 1, d1 + 1, Y + 2, dz + 11, "obsidian"));
        server.runCommand(fill(d0, Y, dz, d1, Y + 1, dz + 10, "air"));
        server.runCommand(fill(d0 + 4, Y, dz, d0 + 5, Y + 1, dz + 9, "stone"));
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        server.runCommand("enchant @p minecraft:efficiency 5");
        server.runCommand("tp @p " + (d0 + 2) + ".5 " + Y + " " + dz + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == d0 + 2, 200);
        String detour = body.startObjective("near:" + (d1 - 2) + ":" + Y + ":" + dz + ":0", 600, extra);
        JsonObject avoided = body.terminal(detour, 640, () -> {});
        BlockPos detourEnd = context.computeOnClient(client -> client.player.blockPosition());
        boolean wallIntact = server.computeOnServer(sv -> {
            for (BlockPos cell : BlockPos.betweenClosed(d0 + 4, Y, dz, d0 + 5, Y + 1, dz + 9)) {
                if (!sv.overworld().getBlockState(cell).is(net.minecraft.world.level.block.Blocks.STONE)) return false;
            }
            return true;
        });
        String bypass = "status=" + avoided.get("status") + " reason=" + avoided.get("reason") + " at=" + detourEnd;
        check("completed".equals(avoided.get("status").getAsString()) && detourEnd.getX() == d1 - 2
            && detourEnd.getZ() == dz && wallIntact && avoided.get("allow_break").getAsBoolean(),
            "expected to bypass the wall and restore ordinary movement settings: " + bypass);
        System.out.println("MINEBOT_DIG PASS bypassed " + bypass);
    }

    /**
     * Building a 4x5 portal frame with placeBlock (including y = feet + 4 from ground),
     * removing one stray block inside with mineBlock, and approaching with protect_blocks:
     * zero stray scaffold placed inside, zero frame obsidian broken, and the portal lights.
     */
    private static void portalFrameAtomic(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int pz = Z + 12, x0 = X + 1;
        server.runCommand("forceload add " + (x0 - 8) + " " + (pz - 8) + " " + (x0 + 12) + " " + (pz + 8));
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!player]");
        server.runCommand(fill(x0 - 4, Y - 1, pz - 5, x0 + 8, Y - 1, pz + 5, "stone"));
        server.runCommand(fill(x0 - 4, Y, pz - 5, x0 + 8, Y + 7, pz + 5, "air"));
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:obsidian 16");
        server.runCommand("give @p minecraft:cobblestone 16");
        server.runCommand("give @p minecraft:diamond_pickaxe 1");
        server.runCommand("give @p minecraft:flint_and_steel 1");
        server.runCommand("tp @p " + (x0 + 1) + ".5 " + Y + " " + (pz + 2) + ".5 180 0");
        context.waitFor(client -> client.player.onGround()
            && countItem(client, "obsidian") == 16 && countItem(client, "flint_and_steel") == 1, 200);

        int[][] frame = {
            {0, 0}, {1, 0}, {2, 0}, {3, 0},
            {0, 1}, {0, 2}, {0, 3}, {0, 4},
            {3, 1}, {3, 2}, {3, 3}, {3, 4},
            {1, 4}, {2, 4},
        };
        for (int[] cell : frame) {
            BlockPos pos = new BlockPos(x0 + cell[0], Y + cell[1], pz);
            JsonObject place = new JsonObject();
            place.add("target", xyz(pos));
            place.addProperty("block_type", "obsidian");
            JsonObject placed = body.command("placeBlock", place, 300);
            int edits = placed.has("world_edit_count") ? placed.get("world_edit_count").getAsInt() : -1;
            check("completed".equals(placed.get("status").getAsString()) && edits == 1,
                "portal placeBlock " + pos + " failed or added stray blocks: " + placed);
        }
        // Zero stray blocks inside the 2x3 opening.
        for (int dx = 1; dx <= 2; dx++) {
            for (int dy = 1; dy <= 3; dy++) {
                BlockPos inside = new BlockPos(x0 + dx, Y + dy, pz);
                check("air".equals(block(server, inside)), "stray block inside portal at " + inside + ": " + block(server, inside));
            }
        }
        // Single-block mineBlock removes one stray block inside without touching obsidian frame.
        BlockPos stray = new BlockPos(x0 + 1, Y + 1, pz);
        server.runCommand("setblock " + stray.getX() + " " + stray.getY() + " " + stray.getZ() + " minecraft:cobblestone");
        settle(context, () -> "cobblestone".equals(block(server, stray)));
        JsonObject mine = new JsonObject();
        mine.add("target", xyz(stray));
        mine.addProperty("block_type", "cobblestone");
        JsonObject mined = body.command("mineBlock", mine, 300);
        int mineEdits = mined.has("world_edit_count") ? mined.get("world_edit_count").getAsInt() : -1;
        check("completed".equals(mined.get("status").getAsString()) && mineEdits == 1 && "air".equals(block(server, stray)),
            "atomic mineBlock failed or broke neighbors: " + mined);
        for (int[] cell : frame) {
            BlockPos pos = new BlockPos(x0 + cell[0], Y + cell[1], pz);
            check("obsidian".equals(block(server, pos)), "frame damaged after mineBlock at " + pos + ": " + block(server, pos));
        }
        // Approach with max_dig=2 and protect_blocks=[bottom obsidian] must walk around, never break target.
        BlockPos igniteBase = new BlockPos(x0 + 1, Y, pz);
        server.runCommand("tp @p " + (x0 + 1) + ".5 " + Y + " " + (pz - 2) + ".5 0 0");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getZ() == pz - 2, 200);
        JsonObject extra = new JsonObject();
        JsonObject nav = new JsonObject();
        nav.addProperty("max_dig", 2);
        JsonArray protect = new JsonArray();
        protect.add(xyz(igniteBase));
        nav.add("protect_blocks", protect);
        extra.add("navigation", nav);
        String walkId = body.startObjective("near:" + (x0 + 1) + ":" + Y + ":" + (pz + 2) + ":0", 600, extra);
        JsonObject walked = body.terminal(walkId, 640, () -> {});
        check("completed".equals(walked.get("status").getAsString()), "protected approach failed: " + walked);
        check("obsidian".equals(block(server, igniteBase)), "protected target obsidian was broken: " + block(server, igniteBase));
        // Ignite and confirm portal activates.
        use(context, body, "flint_and_steel", igniteBase.getX() + 0.5, igniteBase.getY() + 0.99, igniteBase.getZ() + 0.5);
        settle(context, () -> "nether_portal".equals(block(server, stray)));
        check("nether_portal".equals(block(server, stray)), "portal did not light: " + block(server, stray));
        System.out.println("MINEBOT_PORTAL_ATOMIC PASS");
    }

    /**
     * A walk knocked back each time it gets on goes round the same cells: it
     * stops by itself well before its deadline and names the cells.
     */
    /**
     * A walk that starts with the Body inside a two-block plant (large fern, tall grass): on flat ground, and
     * standing on the edge of a ledge with its own cell over the plant's lower half below. Each walk goes to a
     * point twenty blocks off and five up a slope.
     */
    /**
     * The hillside where a walk from inside a large fern made no progress: the same seed, the same stand
     * (centre over the fern's upper half, the box still on the block beside), the same goal up the hill.
     */
    private static void plantSeedWalk(ClientGameTestContext context) {
        try (TestSingleplayerContext world = context.worldBuilder().setUseConsistentSettings(false).adjustSettings(settings -> {
            settings.setName("MineBotPlantSeed");
            settings.setSeed(System.getenv().getOrDefault("MINEBOT_PLANT_SEED", "-9019727607551924451"));
            settings.setGenerateStructures(true);
        }).create()) {
            TestServerContext server = world.getServer();
            server.runCommand("difficulty peaceful");
            server.runCommand("time set day");
            server.runCommand("gamerule minecraft:spawn_mobs false");
            server.runCommand("gamemode survival @p");
            server.runCommand("forceload add -70 30 0 100");
            world.getClientLevel().waitForChunksDownload();
            for (int tick = 0; !server.computeOnServer(s -> s.overworld().isLoaded(new BlockPos(-18, 75, 59))
                && s.overworld().isLoaded(new BlockPos(-38, 70, 61))); tick++) {
                check(tick < 600, "the hillside's chunks did not load");
                context.waitTick();
            }
            StringBuilder map = new StringBuilder();
            for (int y = 72; y >= 67; y--) {
                map.append("\ny=").append(y);
                for (int z = 57; z <= 65; z++) {
                    map.append("\n z=").append(z).append(':');
                    for (int x = -42; x <= -34; x++) {
                        final BlockPos cell = new BlockPos(x, y, z);
                        String name = server.computeOnServer(s -> BuiltInRegistries.BLOCK.getKey(s.overworld().getBlockState(cell).getBlock()).getPath());
                        map.append(' ').append(String.format("%-10.10s", name));
                    }
                }
            }
            System.out.println("MINEBOT_PLANT_SEED terrain x=-42..-34" + map);
            server.runCommand("clear @p");
            server.runCommand("give @p minecraft:stone_pickaxe");
            server.runCommand("give @p minecraft:cobblestone 11");
            context.runOnClient(client -> BaritoneAPI.getSettings().allowInventory.value = true);
            server.runCommand("tp @p -37.85 70 61.23 -90 60");
            context.waitFor(client -> client.player.onGround(), 200);
            context.waitTicks(40);
            String start = context.computeOnClient(client -> client.player.position() + " in "
                + client.level.getBlockState(client.player.blockPosition()));
            try (BodyIpc body = BodyIpc.connect(context)) {
                StringBuilder failures = new StringBuilder();
                for (int attempt = 0; attempt < 1; attempt++) {
                    long started = System.nanoTime();
                    String id = body.startObjective("near:-18:75:59:2", 1200, false);
                    JsonObject terminal = body.terminal(id, 1240, () -> {});
                    double seconds = (System.nanoTime() - started) / 1e9;
                    BlockPos end = context.computeOnClient(client -> client.player.blockPosition());
                    boolean arrived = Math.abs(end.getX() + 18) <= 3 && Math.abs(end.getZ() - 59) <= 3;
                    String summary = "start=" + start + " status=" + terminal.get("status") + " reason=" + terminal.get("reason")
                        + " end=" + end + " seconds=" + String.format("%.1f", seconds) + " navigation=" + terminal.get("navigation");
                    System.out.println("MINEBOT_PLANT_SEED " + (arrived ? "PASS " : "FAIL ") + summary);
                    if (!arrived) failures.append("\n").append(summary);
                    server.runCommand("tp @p -37.85 70 61.23 -90 60");
                    context.waitFor(client -> client.player.onGround(), 200);
                    context.waitTicks(40);
                }
                check(failures.length() == 0, "the walk from the fern on the hillside did not arrive:" + failures);
            }
        }
    }

    private static void plantStartWalk(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int z = Z + 3, x0 = X - 6, x1 = X + 30, goalX = X + 20;
        server.runCommand("forceload add " + (x0 - 4) + " " + (z - 10) + " " + (x1 + 4) + " " + (z + 10));
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!player]");
        StringBuilder failures = new StringBuilder();
        for (String scene : System.getenv().getOrDefault("MINEBOT_PLANT_SCENES", "fern_flat,grass_flat,fern_edge,grass_edge,fern_dip,grass_dip").split(",")) {
            boolean dip = scene.endsWith("_dip"), edge = dip || scene.endsWith("_edge");
            var plant = scene.startsWith("fern") ? net.minecraft.world.level.block.Blocks.LARGE_FERN
                : net.minecraft.world.level.block.Blocks.TALL_GRASS;
            server.runCommand(fill(x0, Y - 3, z - 6, x1, Y + 10, z + 6, "air"));
            for (int x = x0; x <= x1; x++) {
                int top = Y + Math.max(0, Math.min(5, (x - X + 1) / 3));
                server.runCommand(fill(x, Y - 4, z - 6, x, top - 1, z + 6, "grass_block"));
            }
            // On the edge: the row south of the start is a block lower, and the plant grows there.
            BlockPos lower = edge ? new BlockPos(X, Y - 1, z + 1) : new BlockPos(X, Y, z);
            if (dip) {
                // A one-cell dip with the plant in it, and the ledge walled but toward it: the way on goes over
                // or through the plant's cell, as on the hillside where the Body stood.
                server.runCommand(fill(X, Y - 1, z + 1, X, Y - 1, z + 1, "air"));
                server.runCommand(fill(X - 1, Y, z - 1, X + 1, Y + 1, z - 1, "stone"));
                server.runCommand(fill(X - 1, Y, z, X - 1, Y + 1, z, "stone"));
                server.runCommand(fill(X + 1, Y, z, X + 1, Y + 1, z, "stone"));
            } else if (edge) server.runCommand(fill(X - 1, Y - 1, z + 1, X + 1, Y - 1, z + 3, "air"));
            server.runOnServer(sv -> net.minecraft.world.level.block.DoublePlantBlock.placeAt(
                sv.overworld(), plant.defaultBlockState(), lower, 3));
            server.runCommand("clear @p");
            // The edge start as the run had it: the Body's centre over the plant cell, its box still on the ledge.
            String at = edge ? (X + 0.65) + " " + Y + " " + (z + 1.23) : X + ".5 " + Y + " " + z + ".5";
            server.runCommand("tp @p " + at + " -90 60");
            context.waitFor(client -> client.player.onGround() && Math.abs(client.player.getY() - Y) < 0.01, 200);
            settle(context, () -> false);
            BlockPos feet = context.computeOnClient(client -> client.player.blockPosition());
            String inside = context.computeOnClient(client -> client.level.getBlockState(client.player.blockPosition()).toString());
            // The Body's own cells are named and said to be passable; the ground beside it says the slope.
            JsonObject sensed = body.state();
            JsonObject others = sensed.getAsJsonObject("spatial_sense").getAsJsonObject("others");
            JsonObject own = others.has("0,0,0") ? others.getAsJsonObject("0,0,0") : others.getAsJsonObject("0,-1,0");
            String plantName = BuiltInRegistries.BLOCK.getKey(plant).getPath();
            check(own != null && plantName.equals(own.get("block").getAsString()) && own.get("passable").getAsBoolean(),
                scene + ": the plant the Body stands in is not named passable: " + others);
            JsonObject surface = sensed.getAsJsonObject("surface");
            check(surface.has("walled") && !surface.get("walled").getAsBoolean()
                && surface.getAsJsonObject("ground_sides").get("E").getAsInt() > surface.getAsJsonObject("ground_sides").get("W").getAsInt(),
                scene + ": the slope is not in the surface fact: " + surface);
            long started = System.nanoTime();
            String id = body.startObjective("near:" + goalX + ":" + (Y + 5) + ":" + z + ":1", 1200, false);
            JsonObject terminal = body.terminal(id, 1240, () -> {});
            double seconds = (System.nanoTime() - started) / 1e9;
            BlockPos end = context.computeOnClient(client -> client.player.blockPosition());
            String summary = scene + " start=" + feet + " in=" + inside + " status=" + terminal.get("status")
                + " reason=" + terminal.get("reason") + " end=" + end + " seconds=" + String.format("%.1f", seconds)
                + " navigation=" + terminal.get("navigation");
            boolean arrived = Math.abs(end.getX() - goalX) <= 2 && Math.abs(end.getZ() - z) <= 2;
            System.out.println("MINEBOT_PLANT " + (arrived ? "PASS " : "FAIL ") + summary);
            if (!arrived) failures.append("\n").append(summary);
        }
        check(failures.length() == 0, "walks from inside a plant did not arrive:" + failures);
    }

    private static void walkCirclingStops(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int z = Z + 3, x0 = X - 4, x1 = X + 30, goal = X + 20;
        server.runCommand("forceload add " + (x0 - 4) + " " + (z - 10) + " " + (x1 + 4) + " " + (z + 10));
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!player]");
        server.runCommand(fill(x0, Y - 1, z - 6, x1, Y + 6, z + 6, "air"));
        server.runCommand(fill(x0, Y - 2, z - 6, x1, Y - 1, z + 6, "stone"));
        server.runCommand("tp @p " + X + ".5 " + Y + " " + z + ".5 -90 0");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == X
            && client.player.blockPosition().getZ() == z, 200);
        long started = System.nanoTime();
        String id = body.startObjective("near:" + goal + ":" + Y + ":" + z + ":1", 1200, false);
        JsonObject terminal = body.terminal(id, 1240, () -> {
            double x = server.computeOnServer(sv -> sv.getPlayerList().getPlayers().get(0).getX());
            if (x >= X + 2.0) server.runCommand("tp @p " + X + ".5 " + Y + " " + z + ".5");
        });
        double seconds = (System.nanoTime() - started) / 1e9;
        JsonObject navigation = terminal.has("navigation") ? terminal.getAsJsonObject("navigation") : new JsonObject();
        JsonArray cells = navigation.has("circled_cells") ? navigation.getAsJsonArray("circled_cells") : new JsonArray();
        String summary = "status=" + terminal.get("status") + " reason=" + terminal.get("reason")
            + " cells=" + cells + " seconds=" + String.format("%.1f", seconds);
        check("no_net_progress".equals(terminal.has("reason") ? terminal.get("reason").getAsString() : ""), "the circling walk did not stop itself: " + summary);
        check(!cells.isEmpty() && cells.size() <= 4, "the circled cells were not named: " + summary);
        for (var cell : cells) {
            int cx = cell.getAsJsonArray().get(0).getAsInt();
            check(cx >= X && cx <= X + 2, "a named cell is not one it went round: " + summary);
        }
        System.out.println("MINEBOT_CIRCLE PASS walkCirclingStops " + summary);
    }

    private static void pathAroundCloud(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int z = Z + 3, x0 = X - 4, x1 = X + 30, goal = X + 20, cloudX = X + 10;
        server.runCommand("forceload add " + (x0 - 4) + " " + (z - 10) + " " + (x1 + 4) + " " + (z + 10));
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!player]");
        server.runCommand(fill(x0, Y - 1, z - 7, x1, Y + 6, z + 7, "air"));
        server.runCommand(fill(x0, Y - 2, z - 7, x1, Y - 1, z + 7, "stone"));
        server.runCommand("clear @p");
        server.runCommand("tp @p " + X + ".5 " + Y + " " + z + ".5 -90 0");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == X
            && client.player.blockPosition().getZ() == z, 200);
        // Harmless here (no effect): what is tested is the route around it.
        server.runCommand("summon minecraft:area_effect_cloud " + cloudX + ".5 " + Y + " " + z + ".5"
            + " {Radius:2.5f,Duration:4000,WaitTime:0,RadiusOnUse:0f,RadiusPerTick:0f,"
            + "Particle:{type:\"minecraft:dragon_breath\"}}");
        context.waitFor(client -> client.level.getEntitiesOfClass(net.minecraft.world.entity.AreaEffectCloud.class,
            client.player.getBoundingBox().inflate(20)).size() == 1, 100);
        double[] closest = {Double.MAX_VALUE};
        String id = body.startObjective("near:" + goal + ":" + Y + ":" + z + ":1", 600, false);
        JsonObject terminal = body.terminal(id, 640, () -> {
            double[] xz = server.computeOnServer(sv -> {
                var player = sv.getPlayerList().getPlayers().get(0);
                return new double[] {player.getX(), player.getZ()};
            });
            closest[0] = Math.min(closest[0], Math.hypot(xz[0] - (cloudX + 0.5), xz[1] - (z + 0.5)));
        });
        BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
        String summary = "status=" + terminal.get("status") + " reason=" + terminal.get("reason") + " at=" + at
            + " closest_to_cloud_centre=" + String.format("%.2f", closest[0]) + " radius=2.5";
        server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
        check(Math.abs(at.getX() - goal) <= 2 && Math.abs(at.getZ() - z) <= 2, "walk did not arrive: " + summary);
        check(closest[0] > 2.8, "the walk went through the cloud: " + summary);
        System.out.println("MINEBOT_CLOUD PASS pathAroundCloud " + summary);
    }

    private static void walkLookDown(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int z = Z + 3, x0 = X - 4, x1 = X + 34, goal = X + 18;
        server.runCommand("forceload add " + (x0 - 4) + " " + (z - 10) + " " + (x1 + 4) + " " + (z + 10));
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("gamerule minecraft:mob_griefing false");
        server.runCommand("kill @e[type=!player]");
        server.runCommand(fill(x0, Y - 1, z - 6, x1, Y + 6, z + 6, "air"));
        server.runCommand(fill(x0, Y - 2, z - 6, x1, Y - 1, z + 6, "stone"));
        String walk = "near:" + goal + ":" + Y + ":" + z + ":1";
        int[][] endermen = {{X + 22, z}, {X + 26, z + 1}, {X + 30, z - 1}};
        try {
            server.runCommand("difficulty normal");
            server.runCommand("time set midnight");
            for (boolean lookDown : new boolean[] {true, false}) {
                server.runCommand("kill @e[type=minecraft:enderman]");
                server.runCommand("clear @p");
                // Each stands in a one-deep pit: its eyes at the player's eye height.
                for (int[] at : endermen) {
                    server.runCommand("setblock " + at[0] + " " + (Y - 1) + " " + at[1] + " minecraft:air");
                    server.runCommand("summon minecraft:enderman " + at[0] + ".5 " + (Y - 1) + " " + at[1]
                        + ".5 {PersistenceRequired:1b}");
                }
                server.runCommand("effect give @e[type=minecraft:enderman] minecraft:slowness infinite 255 true");
                // Facing away from them, level, before the walk.
                server.runCommand("tp @p " + X + ".5 " + Y + " " + z + ".5 90 0");
                context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == X
                    && client.player.blockPosition().getZ() == z, 200);
                context.waitTicks(20);
                check(angryEndermen(server) == 0, "endermen were angry before the walk");
                java.util.List<Float> walking = new java.util.ArrayList<>();
                int[] angryTicks = {0};
                double[] last = {Double.NaN, Double.NaN};
                String id = body.startObjective(walk, 600, lookDown);
                JsonObject terminal = body.terminal(id, 640, () -> {
                    float pitch = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getXRot());
                    double[] xz = server.computeOnServer(s -> {
                        var player = s.getPlayerList().getPlayers().get(0);
                        return new double[] {player.getX(), player.getZ()};
                    });
                    if (!Double.isNaN(last[0]) && Math.hypot(xz[0] - last[0], xz[1] - last[1]) > 0.02) walking.add(pitch);
                    last[0] = xz[0];
                    last[1] = xz[1];
                    if (angryEndermen(server) > 0) angryTicks[0]++;
                });
                BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
                int angry = angryEndermen(server);
                float min = walking.stream().min(Float::compare).orElse(Float.NaN);
                float max = walking.stream().max(Float::compare).orElse(Float.NaN);
                String summary = "look_down=" + lookDown + " status=" + terminal.get("status") + " reason="
                    + terminal.get("reason") + " at=" + at + " walking_ticks=" + walking.size() + " server_pitch="
                    + min + ".." + max + " angry_now=" + angry + " angry_ticks=" + angryTicks[0];
                if (lookDown) {
                    // Without it, angry endermen may stop the walk: that is reported, not asserted.
                    check(Math.abs(at.getX() - goal) <= 2 && Math.abs(at.getZ() - z) <= 2, "walk did not arrive: " + summary);
                    check(walking.size() >= 10, "too few walking ticks sampled: " + summary);
                    check(min >= 55.0f, "a look_down walk looked up: " + summary);
                    check(angryTicks[0] == 0 && angry == 0, "a look_down walk angered endermen: " + summary);
                }
                System.out.println("MINEBOT_LOOK " + (lookDown ? "PASS walkLookDown " : "OBSERVED walkLevel ") + summary);
            }
            server.runCommand("kill @e[type=minecraft:enderman]");
            server.runCommand("difficulty peaceful");
            // A wall across the whole platform, four high, and no blocks to climb it.
            server.runCommand(fill(X + 9, Y, z - 6, X + 9, Y + 3, z + 6, "stone"));
            server.runCommand("clear @p");
            server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
            server.runCommand("tp @p " + X + ".5 " + Y + " " + z + ".5 90 0");
            context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == X
                && client.player.blockPosition().getZ() == z, 200);
            java.util.List<Float> pitches = new java.util.ArrayList<>();
            java.util.List<Float> walking = new java.util.ArrayList<>();
            double[] last = {Double.NaN, Double.NaN};
            JsonObject terminal = body.terminal(body.startObjective(walk, 800, true), 840, () -> {
                float pitch = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getXRot());
                double[] xz = server.computeOnServer(s -> {
                    var player = s.getPlayerList().getPlayers().get(0);
                    return new double[] {player.getX(), player.getZ()};
                });
                pitches.add(pitch);
                if (!Double.isNaN(last[0]) && Math.hypot(xz[0] - last[0], xz[1] - last[1]) > 0.02) walking.add(pitch);
                last[0] = xz[0];
                last[1] = xz[1];
            });
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            long down = pitches.stream().filter(p -> p >= 55.0f).count();
            long walkingDown = walking.stream().filter(p -> p >= 55.0f).count();
            float min = pitches.stream().min(Float::compare).orElse(Float.NaN);
            String broken = context.computeOnClient(client -> {
                StringBuilder cells = new StringBuilder();
                for (int dz = -6; dz <= 6; dz++) for (int dy = 0; dy <= 3; dy++) {
                    if (client.level.getBlockState(new BlockPos(X + 9, Y + dy, z + dz)).isAir()) {
                        cells.append("[").append(z + dz).append(",").append(Y + dy).append("]");
                    }
                }
                return cells.toString();
            });
            String summary = "status=" + terminal.get("status") + " reason=" + terminal.get("reason") + " at=" + at
                + " broken=" + broken + " ticks=" + pitches.size() + " pitch>=55 on " + down + " min_pitch=" + min
                + " walking_ticks=" + walking.size() + " walking_pitch>=55 on " + walkingDown;
            check("completed".equals(terminal.get("status").getAsString())
                && Math.abs(at.getX() - goal) <= 2 && Math.abs(at.getZ() - z) <= 2, "look_down walk through a wall: " + summary);
            check(!broken.isEmpty(), "the wall was not broken: " + summary);
            check(walking.size() >= 10 && walkingDown * 10 >= walking.size() * 8, "the walk did not look down again: " + summary);
            check(min < 55.0f, "breaking never aimed off the ground: " + summary);
            System.out.println("MINEBOT_LOOK PASS walkLookDownBreaksWall " + summary);
        } finally {
            server.runCommand("kill @e[type=minecraft:enderman]");
            server.runCommand("difficulty peaceful");
            server.runCommand("time set day");
            server.runCommand(fill(x0, Y - 2, z - 6, x1, Y + 6, z + 6, "air"));
            arena(server);
        }
    }

    private static int angryEndermen(TestServerContext server) {
        return server.computeOnServer(s -> (int) s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.monster.EnderMan.class,
            new net.minecraft.world.phys.AABB(X - 64, Y - 32, Z - 64, X + 96, Y + 32, Z + 64))
            .stream().filter(e -> e.getTarget() != null || e.isAngry() || e.isCreepy()).count());
    }

    /** The steps the Body reports are checked
     * cell by cell, a wall and a drop into the void cut them short, a one-block
     * bump is stepped onto, and stepTo carries the player to the named cell. */
    private static void stepsAndStepTo(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        int px = X + 4, pz = Z + 4;
        server.runCommand(fill(px + 2, Y, pz - 2, px + 2, Y + 2, pz + 2, "stone"));      // east: a wall 2 away
        server.runCommand(fill(px - 3, Y - 2, pz - 2, px - 2, Y - 1, pz + 2, "air"));    // west: no ground
        server.runCommand("setblock " + px + " " + Y + " " + (pz + 2) + " minecraft:stone"); // south: a bump
        server.runCommand("clear @p");
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == px
            && client.player.blockPosition().getZ() == pz, 200);
        try {
            JsonObject state = body.state();
            check(state.has("steps") && state.get("steps").isJsonArray(), "state has no steps: " + state);
            java.util.Map<String, String> to = new java.util.HashMap<>();
            for (var value : state.getAsJsonArray("steps")) {
                JsonObject step = value.getAsJsonObject();
                to.put(step.get("direction").getAsString(), step.get("to").toString());
            }
            check(("[" + px + "," + Y + "," + (pz - 4) + "]").equals(to.get("north")), "north step " + to);
            check(("[" + px + "," + Y + "," + (pz + 4) + "]").equals(to.get("south")), "south step over the bump " + to);
            check(!to.containsKey("east") && !to.containsKey("west"), "a wall or the void was stepped through " + to);
            JsonArray cell = new JsonArray();
            cell.add(px); cell.add(Y); cell.add(pz - 4);
            JsonObject step = new JsonObject();
            step.add("target", cell);
            JsonObject terminal = body.command("stepTo", step, 100);
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            check("completed".equals(terminal.get("status").getAsString()) && at.getX() == px
                && Math.abs(at.getZ() - (pz - 4)) <= 1, "stepTo north ended " + terminal.get("status") + " "
                + terminal.get("reason") + " at " + at);
            System.out.println("MINEBOT_STEP PASS stepsAndStepTo " + to + " stepped to " + at);
        } finally {
            arena(server);
        }
    }

    /** A fireball removed the support and lit the ground after the step was chosen. */
    private static void stepGroundChanged(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        int px = X + 4, pz = Z + 4;
        server.runCommand("difficulty normal");
        server.runCommand("tp @p 4.5 120 4.5");
        context.waitFor(c -> c.player.onGround() && c.player.blockPosition().equals(new BlockPos(px, Y, pz)), 120);
        context.waitTicks(5);
        JsonObject step = new JsonObject();
        for (var row : body.state().getAsJsonArray("steps")) {
            JsonObject option = row.getAsJsonObject();
            if ("northeast".equals(option.get("direction").getAsString()) && !option.get("hurts").getAsBoolean())
                step.add("target", option.get("to"));
        }
        check(xyz(new BlockPos(8, 120, 0)).equals(step.get("target")), "fresh diagonal not offered " + step);
        step.addProperty("sampled_ground", true);
        String id = body.startCommand("stepTo", step, 100);
        context.waitFor(c -> c.player.getX() > px + 0.8, 40);
        server.runCommand("setblock 8 118 0 netherrack");
        server.runCommand("setblock 8 119 0 fire");
        server.runCommand("setblock 7 120 1 fire");
        JsonObject result = body.awaitCommand(id, 160);
        context.waitTicks(20);
        BlockPos stopped = context.computeOnClient(c -> c.player.blockPosition());
        float health = context.computeOnClient(c -> c.player.getHealth());
        System.out.println("MINEBOT_STEP changed result=" + result.get("reason") + " at=" + stopped + " hp=" + health);
        check("failed".equals(result.get("status").getAsString())
            && "step_landing_changed".equals(result.get("reason").getAsString())
            && stopped.getX() < 7 && health == 20, "a stale diagonal carried on into fire");
        arena(server);
        server.runCommand("tp @p 4.5 120 4.5");
        context.waitFor(c -> c.player.onGround() && c.player.blockPosition().equals(new BlockPos(px, Y, pz)), 120);
        context.waitTicks(5);
        JsonObject clear = body.command("stepTo", step, 100);
        check("stepped".equals(clear.get("reason").getAsString()), "the restored step failed " + clear.get("reason"));
        System.out.println("MINEBOT_STEP PASS stepGroundChanged");
    }

    /** The target is good. At running speed a foot can still touch the next block
     * before the player's centre has reached the ground. Check the settled stand. */
    private static void stepBesideFire(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        int x = X + 4, start = Z + 4, end = start - 3;
        server.runCommand("difficulty normal");
        server.runCommand("gamerule natural_health_regeneration false");
        server.runCommand("clear @p");
        try {
            for (int dz = 1; dz <= 3; dz++) {
                server.runCommand(fill(x - 1, Y, end + dz, x + 1, Y + dz - 1, end + dz, "stone"));
            }
            server.runCommand(fill(x - 1, Y, start + 1, x + 1, Y + 2, start + 1, "stone"));
            server.runCommand("setblock " + x + " " + (Y - 1) + " " + (end - 1) + " netherrack");
            server.runCommand("setblock " + x + " " + Y + " " + (end - 1) + " fire");
            BlockPos to = new BlockPos(x, Y, end);
            for (double fraction : new double[]{0.8837796513, 0.5, 0.6917558139}) {
                server.runCommand("tp @p " + (x + 0.7) + " " + (Y + 3) + " " + (start + fraction) + " 79 0");
                context.waitFor(c -> c.player.onGround() && c.player.blockPosition().equals(
                    new BlockPos(x, Y + 3, start)), 120);
                context.waitTicks(5);
                JsonObject step = new JsonObject();
                step.add("target", xyz(to));
                step.addProperty("sampled_ground", true);
                JsonObject result = body.command("stepTo", step, 60);
                context.waitTicks(12);
                BlockPos at = context.computeOnClient(c -> c.player.blockPosition());
                boolean intact = server.computeOnServer(s -> {
                    var player = s.getPlayerList().getPlayers().get(0);
                    return player.blockPosition().equals(to) && player.getHealth() == 20 && !player.isOnFire();
                });
                check("stepped".equals(result.get("reason").getAsString()) && at.equals(to) && intact,
                    "unsafe descent from " + fraction + " ended at " + at + " intact=" + intact + " result=" + result);
            }
            System.out.println("MINEBOT_STEP PASS stepBesideFire");
        } finally {
            arena(server);
            server.runCommand("gamerule natural_health_regeneration true");
        }
    }

    /** stepTo with look_down (the Agent's set_walk_gaze reaches Decision's own steps) keeps the
     * pitch the server sees on the ground while stepping; it starts level. */
    private static void stepToLookDown(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        int px = X + 4, pz = Z + 4;
        server.runCommand("clear @p");
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5 0 0");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == px
            && client.player.blockPosition().getZ() == pz, 200);
        context.waitTicks(5);
        try {
            float before = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getXRot());
            JsonArray cell = new JsonArray();
            cell.add(px); cell.add(Y); cell.add(pz - 4);
            JsonObject step = new JsonObject();
            step.add("target", cell);
            step.addProperty("look_down", true);
            java.util.List<Float> moving = new java.util.ArrayList<>();
            double[] last = {Double.NaN, Double.NaN};
            String id = body.startCommand("stepTo", step, 100);
            JsonObject terminal = body.terminal(id, 140, () -> {
                float pitch = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getXRot());
                double[] xz = server.computeOnServer(s -> {
                    var player = s.getPlayerList().getPlayers().get(0);
                    return new double[] {player.getX(), player.getZ()};
                });
                if (!Double.isNaN(last[0]) && Math.hypot(xz[0] - last[0], xz[1] - last[1]) > 0.02) moving.add(pitch);
                last[0] = xz[0];
                last[1] = xz[1];
            });
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            float min = moving.stream().min(Float::compare).orElse(Float.NaN);
            float max = moving.stream().max(Float::compare).orElse(Float.NaN);
            String summary = "status=" + terminal.get("status") + " reason=" + terminal.get("reason") + " at=" + at
                + " pitch_before=" + before + " moving_ticks=" + moving.size() + " server_pitch=" + min + ".." + max;
            check("completed".equals(terminal.get("status").getAsString()) && at.getX() == px
                && Math.abs(at.getZ() - (pz - 4)) <= 1, "stepTo with look_down did not arrive: " + summary);
            check(Math.abs(before) < 10.0f, "the step did not start level: " + summary);
            check(moving.size() >= 3, "too few moving ticks: " + summary);
            check(min >= 55.0f, "stepTo with look_down looked up: " + summary);
            System.out.println("MINEBOT_STEP PASS stepToLookDown " + summary);
        } finally {
            arena(server);
        }
    }

    /** A stone pocket with water pouring in at head height, the obsidian-pit shape. */
    private static void floodedPocket(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("difficulty peaceful");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:iron_pickaxe");
        server.runCommand("give @p minecraft:cobblestone 16");
        server.runCommand(fill(X + 1, Y, Z + 1, X + 3, Y + 3, Z + 3, "stone"));
        server.runCommand(fill(X + 2, Y, Z + 2, X + 2, Y + 1, Z + 2, "air"));
        server.runCommand("setblock " + (X + 3) + " " + (Y + 1) + " " + (Z + 2) + " minecraft:water");
        server.runCommand("tp @p " + (X + 2) + ".5 " + Y + " " + (Z + 2) + ".5");
        context.waitFor(client -> countItem(client, "cobblestone") == 16, 200);
        context.waitTicks(20);
    }

    private static void makeWayOutOfFloodedPocket(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        try {
            floodedPocket(context, server);
            JsonObject terminal = body.awaitCommand(body.startObjective("goto:" + (X + 2) + ":" + Y + ":" + (Z + 10), 1200), 1200);
            check(terminal.has("status") && "completed".equals(terminal.get("status").getAsString()),
                "walk out of the flooded pocket ended " + terminal);
            System.out.println("MINEBOT_ROUTE PASS makeWayOutOfFloodedPocket path_events=" + terminal.get("path_events")
                + " cobblestone_left=" + context.computeOnClient(client -> countItem(client, "cobblestone")));
        } finally {
            server.runCommand(fill(X + 1, Y, Z + 1, X + 3, Y + 3, Z + 3, "air"));
        }
    }

    /** A shaft capped with stone, water pouring in halfway up: the only air is a pocket under the cap. */
    private static void floodedPit(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("difficulty peaceful");
        arena(server);
        server.runCommand(fill(X + 1, Y, Z + 1, X + 3, Y + 7, Z + 3, "air"));
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:iron_pickaxe");
        server.runCommand("give @p minecraft:cobblestone 32");
        server.runCommand(fill(X + 1, Y, Z + 1, X + 3, Y + 7, Z + 3, "stone"));
        server.runCommand(fill(X + 2, Y, Z + 2, X + 2, Y + 5, Z + 2, "air"));
        server.runCommand("setblock " + (X + 3) + " " + (Y + 3) + " " + (Z + 2) + " minecraft:water");
        server.runCommand("tp @p " + (X + 2) + ".5 " + Y + " " + (Z + 2) + ".5");
        context.waitFor(client -> countItem(client, "cobblestone") == 32, 200);
        context.waitTicks(40);
    }

    private static void ascendMakesWayFromFloodedPit(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        try {
            floodedPit(context, server);
            JsonObject terminal = body.command("ascend", new JsonObject(), 2400);
            check(terminal.has("status") && "completed".equals(terminal.get("status").getAsString()),
                "ascend from the flooded pit ended " + terminal);
            int feetY = context.computeOnClient(client -> client.player.blockPosition().getY());
            check(feetY >= Y + 6, "ascend from the flooded pit stopped at y " + feetY);
            System.out.println("MINEBOT_ROUTE PASS ascendMakesWayFromFloodedPit feet_y=" + feetY + " reason=" + terminal.get("reason"));
        } finally {
            server.runCommand(fill(X + 1, Y, Z + 1, X + 3, Y + 9, Z + 3, "air"));
            server.runCommand("tp @p " + X + ".5 " + Y + " " + Z + ".5");
            server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        }
    }

    private static JsonArray coordinates(int x, int y, int z) {
        JsonArray result = new JsonArray();
        result.add(x); result.add(y); result.add(z);
        return result;
    }

    private static void raiseShieldBlocksSkeletonArrows(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:shield");
        server.runCommand("difficulty easy");
        int px = X + 3, pz = Z + 4;
        // A summoned skeleton gets no bow by itself; without one it walks up and punches.
        // The helmet keeps it from burning in the daylight the earlier cases leave.
        server.runCommand("summon minecraft:skeleton " + (px + 10) + ".5 " + Y + " " + pz
            + ".5 {PersistenceRequired:1b,equipment:{mainhand:{id:\"minecraft:bow\",count:1},"
            + "head:{id:\"minecraft:leather_helmet\",count:1}}}");
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "shield") == 1
            && path(client.player.getOffhandItem()).equals("air"), 200);
        // As protection.raise_shield does through equip_item: moveItem, a primitive on the wire, puts the shield in the offhand.
        JsonObject equip = new JsonObject();
        equip.addProperty("from_slot", 0);
        equip.addProperty("to_slot", 40);
        equip.addProperty("count", 1);
        body.primitive("moveItem", equip);
        context.waitFor(client -> path(client.player.getOffhandItem()).equals("shield"), 100);
        context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
            entity -> entity.getType() == net.minecraft.world.entity.EntityType.SKELETON).size() == 1, 100);
        String targetUuid = context.computeOnClient(client -> client.level.getEntities(client.player,
            client.player.getBoundingBox().inflate(16), entity -> entity.getType() == net.minecraft.world.entity.EntityType.SKELETON)
            .stream().map(net.minecraft.world.entity.Entity::getUUID).findFirst().map(java.util.UUID::toString).orElse(""));
        check(!targetUuid.isBlank(), "skeleton was not present at 10 blocks");
        JsonObject action = new JsonObject();
        action.addProperty("target_uuid", targetUuid);
        action.addProperty("duration_ticks", 120);
        float before = context.computeOnClient(client -> client.player.getHealth());
        // Arrows seen server-side while blocking: the skeleton really shot.
        java.util.Set<java.util.UUID> arrows = new java.util.HashSet<>();
        String shieldId = body.startCommand("raiseShield", action, 180);
        JsonObject terminal = body.terminal(shieldId, 220, () -> arrows.addAll(server.computeOnServer(s ->
            s.overworld().getEntities(net.minecraft.world.entity.EntityType.ARROW,
                new net.minecraft.world.phys.AABB(px - 16, Y - 4, pz - 16, px + 16, Y + 8, pz + 16),
                e -> e.getOwner() != null && e.getOwner().getType() == net.minecraft.world.entity.EntityType.SKELETON)
                .stream().map(net.minecraft.world.entity.Entity::getUUID).toList())));
        System.out.println("MINEBOT_PROTECTION shield arrows_seen=" + arrows.size());
        check(!arrows.isEmpty(), "the skeleton shot no arrow during the shield action");
        float after = context.computeOnClient(client -> client.player.getHealth());
        check("completed".equals(terminal.get("status").getAsString()), "raiseShield ended " + terminal);
        check(before == after && terminal.get("health_before").getAsFloat() == terminal.get("health_after").getAsFloat(),
            "shield action changed health from " + before + " to " + after + ": " + terminal);
        check(terminal.get("hits_blocked").getAsInt() > 0, "no blocked hit was reported: " + terminal);
        check(terminal.get("blocking_ticks").getAsInt() > 0, "shield was never observed blocking: " + terminal);
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("time set day");
        server.runCommand("gamerule minecraft:natural_health_regeneration true");
        server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        context.waitFor(client -> client.player.getHealth() == 20, 200);
        System.out.println("MINEBOT_PROTECTION PASS raiseShieldBlocksSkeletonArrows health_unchanged=true " + terminal);
    }

    private static void raiseShieldWithoutShieldReportsNoShield(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("difficulty easy");
        int px = X + 3, pz = Z + 4;
        server.runCommand("summon minecraft:skeleton " + (px + 10) + ".5 " + Y + " " + pz
            + ".5 {PersistenceRequired:1b,equipment:{mainhand:{id:\"minecraft:bow\",count:1},"
            + "head:{id:\"minecraft:leather_helmet\",count:1}}}");
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && path(client.player.getOffhandItem()).equals("air"), 200);
        context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
            entity -> entity.getType() == net.minecraft.world.entity.EntityType.SKELETON).size() == 1, 100);
        String targetUuid = context.computeOnClient(client -> client.level.getEntities(client.player,
            client.player.getBoundingBox().inflate(16), entity -> entity.getType() == net.minecraft.world.entity.EntityType.SKELETON)
            .stream().map(net.minecraft.world.entity.Entity::getUUID).findFirst().map(java.util.UUID::toString).orElse(""));
        check(!targetUuid.isBlank(), "skeleton was not present for no-shield result");
        JsonObject action = new JsonObject();
        action.addProperty("target_uuid", targetUuid);
        action.addProperty("duration_ticks", 20);
        String actionId = body.startCommand("raiseShield", action, 40);
        JsonObject terminal = body.terminal(actionId, 60, () -> {});
        check("failed".equals(terminal.get("status").getAsString())
            && "no_shield".equals(terminal.get("reason").getAsString()), "missing shield ended " + terminal);
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        System.out.println("MINEBOT_PROTECTION PASS raiseShieldWithoutShieldReportsNoShield " + terminal);
    }

    private static void carriedBedCases(ClientGameTestContext context, TestServerContext server, BodyIpc body, String only) {
        check(only.isEmpty() || only.equals("carriedBedSleepsAndRecovers") || only.equals("carriedBedReportsSleepDenial")
                || only.equals("carriedBedTurnsToAnOpenSide"),
            "unknown carried bed GameTest case: " + only);
        for (String name : new String[]{"carriedBedSleepsAndRecovers", "carriedBedReportsSleepDenial", "carriedBedTurnsToAnOpenSide"}) {
            if (!only.isEmpty() && !only.equals(name)) continue;
            server.runCommand("difficulty peaceful");
            server.runCommand("kill @e[type=!player]");
            arena(server);
            server.runCommand("clear @p");
            server.runCommand("give @p minecraft:white_bed");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 0 0");
            if (name.equals("carriedBedTurnsToAnOpenSide")) {
                // Facing south (yaw 0) at a stone wall: only the old facing-cell check
                // fails here (production line: the side loop in tickPlaceBedAndSleep).
                server.runCommand("setblock " + (X + 3) + " " + Y + " " + (Z + 5) + " minecraft:stone");
                server.runCommand("time set midnight");
            } else if (name.equals("carriedBedSleepsAndRecovers")) server.runCommand("time set midnight");
            else {
                server.runCommand("time set midnight");
                server.runCommand("difficulty easy");
                server.runCommand("summon minecraft:zombie " + (X + 8) + ".5 " + Y + " " + (Z + 4) + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
            }
            context.waitFor(client -> client.player.onGround() && countItem(client, "white_bed") == 1, 200);
            JsonObject terminal = body.command("placeBedAndSleep", new JsonObject(), 6000);
            int bedCount = countItem(context, "white_bed");
            if (name.equals("carriedBedTurnsToAnOpenSide")) {
                check("completed".equals(terminal.get("status").getAsString()) && bedCount == 1
                    && terminal.get("bed_recovered").getAsBoolean() && terminal.has("bed_blocked_cells")
                    && "foot_cell_occupied".equals(terminal.getAsJsonArray("bed_blocked_cells").get(0).getAsJsonObject()
                        .get("blocked").getAsString()),
                    "carried bed did not turn to an open side: " + terminal);
                server.runCommand("setblock " + (X + 3) + " " + Y + " " + (Z + 5) + " minecraft:air");
            } else if (name.equals("carriedBedSleepsAndRecovers")) {
                check("completed".equals(terminal.get("status").getAsString()) && bedCount == 1
                    && terminal.get("bed_recovered").getAsBoolean(), "carried bed did not sleep and return: " + terminal);
            } else {
                check("cannot_sleep_now".equals(terminal.get("reason").getAsString())
                    && terminal.get("bed_game_message").getAsString().length() > 0
                    && terminal.get("bed_recovered").getAsBoolean() && bedCount == 1,
                    "sleep denial omitted the game's message or bed recovery: " + terminal);
            }
            server.runCommand("difficulty peaceful");
            server.runCommand("kill @e[type=!player]");
            server.runCommand("time set day");
            server.runCommand("gamerule minecraft:natural_health_regeneration true");
            server.runCommand("effect give @p minecraft:instant_health 1 10 true");
            context.waitFor(client -> client.player.getHealth() == 20, 200);
            System.out.println("MINEBOT_PROTECTION PASS " + name + " bed_count=" + bedCount + " " + terminal);
        }
    }

    /** The game's own words on the respawn point, and the world spawn, reach the state:
     * sleeping in the carried bed sets the respawn
     * point to it; with the bed picked up again, dying finds no bed. */
    private static void spawnMessagesReachTheState(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("setworldspawn " + (X + 6) + " " + Y + " " + (Z + 6));
        server.runCommand("give @p minecraft:white_bed");
        server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        server.runCommand("time set midnight");
        context.waitFor(client -> client.player.onGround() && countItem(client, "white_bed") == 1, 200);
        JsonObject spawn = body.state().getAsJsonObject("world_spawn");
        check(spawn != null && "minecraft:overworld".equals(spawn.get("dimension").getAsString())
                && spawn.getAsJsonArray("pos").get(0).getAsInt() == X + 6
                && spawn.getAsJsonArray("pos").get(2).getAsInt() == Z + 6,
            "the state's world spawn is not the one set: " + spawn);
        JsonObject terminal = body.command("placeBedAndSleep", new JsonObject(), 6000);
        check("completed".equals(terminal.get("status").getAsString()), "placeBedAndSleep ended " + terminal);
        JsonObject set = body.state().getAsJsonObject("spawn_message");
        check(set != null && SpawnMessage.SET.equals(set.get("key").getAsString()) && set.has("block")
                && "white_bed".equals(set.get("block").getAsString()) && set.getAsJsonArray("pos").size() == 3,
            "sleeping did not leave 'Respawn point set' with the bed in the state: " + set);
        // placeBedAndSleep picked the bed up again, so dying finds no bed.
        server.runCommand("kill @p");
        context.waitFor(client -> client.player == null || !client.player.isAlive()
            || client.screen instanceof net.minecraft.client.gui.screens.DeathScreen, 200);
        context.waitFor(client -> client.player != null && client.player.isAlive()
            && !(client.screen instanceof net.minecraft.client.gui.screens.DeathScreen), 400);
        JsonObject lost = null;
        for (int tick = 0; tick < 100; tick++) {
            lost = body.state().getAsJsonObject("spawn_message");
            if (lost != null && SpawnMessage.NOT_VALID.equals(lost.get("key").getAsString())) break;
            context.waitTick();
        }
        check(lost != null && SpawnMessage.NOT_VALID.equals(lost.get("key").getAsString())
                && lost.get("seq").getAsLong() > set.get("seq").getAsLong(),
            "respawning without the bed did not leave 'no home bed' in the state: " + lost);
        server.runCommand("time set day");
        server.runCommand("setworldspawn " + (X + 3) + " " + Y + " " + (Z + 4));
        server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        context.waitFor(client -> client.player.onGround(), 200);
        System.out.println("MINEBOT_SPAWN_MESSAGES PASS set=" + set + " lost=" + lost + " world_spawn=" + spawn);
    }

    /** What a use's receipt reads: a click on a bed with a block over its head leaves the server's
     * "obstructed" in the state's game_messages, and the bed cell the click hit in last_use. */
    private static void bedRefusalReachesTheState(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        BlockPos head = new BlockPos(X + 6, Y, Z + 4), foot = head.west(), over = head.above();
        server.runCommand("setblock " + head.getX() + " " + Y + " " + head.getZ() + " minecraft:red_bed[facing=east,part=head]");
        server.runCommand("setblock " + foot.getX() + " " + Y + " " + foot.getZ() + " minecraft:red_bed[facing=east,part=foot]");
        server.runCommand("setblock " + over.getX() + " " + over.getY() + " " + over.getZ() + " minecraft:cobblestone");
        server.runCommand("time set midnight");
        server.runCommand("tp @p " + (X + 6) + ".5 " + Y + " " + (Z + 2) + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getZ() == Z + 2
            && client.level.getBlockState(head).getBlock() == net.minecraft.world.level.block.Blocks.RED_BED
            && client.level.getBlockState(over).getBlock() == net.minecraft.world.level.block.Blocks.COBBLESTONE, 200);
        long saidBefore = 0;
        for (var said : body.state().getAsJsonArray("game_messages")) saidBefore = Math.max(saidBefore, said.getAsJsonObject().get("seq").getAsLong());
        JsonObject look = new JsonObject();
        look.add("target", xyz(new net.minecraft.world.phys.Vec3(head.getX() + 0.5, head.getY() + 0.5, head.getZ() + 0.5)));
        body.primitive("lookAt", look);
        JsonObject use = new JsonObject();
        use.addProperty("mode", "once");
        use.addProperty("ticks", 1);
        JsonObject used = body.command("useItem", use, 200);
        JsonObject refusal = null, state = null;
        for (int tick = 0; tick < 100 && refusal == null; tick++) {
            state = body.state();
            for (var said : state.getAsJsonArray("game_messages")) {
                JsonObject message = said.getAsJsonObject();
                if (message.get("seq").getAsLong() > saidBefore && "block.minecraft.bed.obstructed".equals(message.get("key").getAsString())) refusal = message;
            }
            if (refusal == null) context.waitTick();
        }
        JsonObject hit = state.getAsJsonObject("last_use");
        check(refusal != null, "the bed's refusal did not reach the state's game_messages: use " + used + " state messages " + state.get("game_messages"));
        check(hit != null && hit.getAsJsonArray("pos").equals(xyz(head)) && "red_bed".equals(hit.get("block").getAsString()),
            "last_use is not the bed head clicked: " + hit);
        System.out.println("MINEBOT_USE_RECEIPT PASS bedRefusal said=" + refusal + " hit=" + hit);

        // What go_to_bed(sleep) waits on: the state says sleeping on lying down, and only the night
        // skip (about 100 ticks later) turns it false, with the clock then outside the sleep window.
        // The test world holds the clock still; the skip sets the clock only while it runs.
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.ADVANCE_TIME, true, s));
        server.runCommand("setblock " + over.getX() + " " + over.getY() + " " + over.getZ() + " minecraft:air");
        context.waitFor(client -> client.level.getBlockState(over).isAir(), 100);
        body.primitive("lookAt", look);
        body.command("useItem", use, 200);
        long lay = -1, woke = -1;
        JsonObject night = null, dawn = null;
        for (int poll = 0; poll < 400 && woke < 0; poll++) {
            JsonObject now = body.state();
            long tick = context.computeOnClient(client -> client.level.getGameTime());
            boolean asleep = now.get("sleeping").getAsBoolean();
            if (asleep && lay < 0) { lay = tick; night = now; }
            if (!asleep && lay >= 0) { woke = tick; dawn = now; }
            if (woke < 0) context.waitTick();
        }
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.ADVANCE_TIME, false, s));
        server.runCommand(fill(foot.getX(), Y, head.getZ(), head.getX(), Y + 1, head.getZ(), "air"));
        server.runCommand("time set day");
        check(lay >= 0 && night.get("time").getAsInt() >= 12542, "the state never said sleeping after the bed use: " + night);
        check(woke - lay >= 80 && dawn.get("time").getAsInt() < 12542 && !dawn.get("dark_outside").getAsBoolean(),
            "the state stopped sleeping before the night skip: lay " + lay + " woke " + woke + " dawn " + dawn);
        System.out.println("MINEBOT_USE_RECEIPT PASS nightSkip slept_ticks=" + (woke - lay)
            + " time " + night.get("time") + " -> " + dawn.get("time"));
    }

    /** What store_items and take_items stand on: the client reads all
     * 54 slots of a double chest, and moves a stack into its second half and back out, checked on the server. */
    private static void chestTransfersReachBothHalves(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("time set day");
        arena(server);
        server.runCommand("clear @p");
        // A left chest facing north joins the right one east of it.
        BlockPos left = new BlockPos(X + 5, Y, Z + 6), right = new BlockPos(X + 6, Y, Z + 6);
        server.runCommand("setblock " + left.getX() + " " + Y + " " + left.getZ() + " minecraft:chest[facing=north,type=left]");
        server.runCommand("setblock " + right.getX() + " " + Y + " " + right.getZ() + " minecraft:chest[facing=north,type=right]");
        server.runCommand("item replace block " + right.getX() + " " + Y + " " + right.getZ()
            + " container.0 with minecraft:cobblestone 64");
        server.runCommand("give @p minecraft:dirt 10");
        server.runCommand("tp @p " + (X + 5) + ".5 " + Y + " " + (Z + 4) + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "dirt") == 10, 200);
        int dirtSlot = context.computeOnClient(client -> {
            for (int slot = 0; slot < 36; slot++) if ("dirt".equals(path(client.player.getInventory().getItem(slot)))) return slot;
            return -1;
        });
        JsonObject where = new JsonObject();
        JsonArray pos = new JsonArray();
        pos.add(left.getX()); pos.add(left.getY()); pos.add(left.getZ());
        where.add("pos", pos);
        JsonObject before = body.control("container_read", where);
        check(before.get("ok").getAsBoolean() && before.getAsJsonObject("data").getAsJsonArray("slots").size() == 54
                && slotCount(before, "cobblestone") == 64,
            "the double chest was not read whole: " + before);

        JsonObject store = transfer(pos, "bot_to_container", 30, dirtSlot);
        JsonObject stored = body.command("containerTransfer", store, 200);
        JsonObject after = body.control("container_read", where);
        JsonObject thirty = after.getAsJsonObject("data").getAsJsonArray("slots").get(30).getAsJsonObject();
        check("completed".equals(stored.get("status").getAsString()) && stored.get("count").getAsInt() == 10
                && thirty.has("item") && "minecraft:dirt".equals(thirty.get("item").getAsString())
                && thirty.get("count").getAsInt() == 10
                && chestCount(server, left, "dirt") + chestCount(server, right, "dirt") == 10 && countItem(context, "dirt") == 0,
            "storing into slot 30 ended " + stored + "; slot 30 reads " + thirty);

        JsonObject taken = body.command("containerTransfer", transfer(pos, "container_to_bot", 30, dirtSlot), 200);
        check("completed".equals(taken.get("status").getAsString()) && countItem(context, "dirt") == 10
                && chestCount(server, left, "dirt") + chestCount(server, right, "dirt") == 0
                && chestCount(server, left, "cobblestone") + chestCount(server, right, "cobblestone") == 64,
            "taking slot 30 back ended " + taken + "; inventory " + inventory(context));
        server.runCommand(fill(X + 5, Y, Z + 6, X + 6, Y, Z + 6, "air"));
        server.runCommand("clear @p");
        System.out.println("MINEBOT_CHEST PASS stored=" + stored.get("count") + " taken=" + taken.get("count"));
    }

    private static JsonObject transfer(JsonArray pos, String direction, int containerSlot, int botSlot) {
        JsonObject params = new JsonObject();
        params.add("pos", pos);
        params.addProperty("direction", direction);
        params.addProperty("container_slot", containerSlot);
        params.addProperty("bot_slot", botSlot);
        params.addProperty("count", 10);
        params.addProperty("item", "dirt");
        return params;
    }

    private static int slotCount(JsonObject read, String item) {
        int total = 0;
        for (var element : read.getAsJsonObject("data").getAsJsonArray("slots")) {
            JsonObject slot = element.getAsJsonObject();
            if (slot.has("item") && slot.get("item").getAsString().equals("minecraft:" + item)) total += slot.get("count").getAsInt();
        }
        return total;
    }

    private static int chestCount(TestServerContext server, BlockPos pos, String item) {
        return server.computeOnServer(s -> {
            if (!(s.overworld().getBlockEntity(pos) instanceof net.minecraft.world.level.block.entity.ChestBlockEntity chest)) return -1;
            int total = 0;
            for (int slot = 0; slot < chest.getContainerSize(); slot++) {
                ItemStack stack = chest.getItem(slot);
                if (!stack.isEmpty() && path(stack).equals(item)) total += stack.getCount();
            }
            return total;
        });
    }

    private static void shelterCases(ClientGameTestContext context, TestServerContext server, BodyIpc body, String only) {
        check(only.isEmpty() || java.util.Set.of("shelter", "shelterSealsAgainstZombie", "shelterRefusesInsufficientBlocks",
            "shelterHandlesOccupiedWallTruthfully", "shelterFillsOnlyTunnelOpenings", "shelterLookOutClosesHeadPort",
            "shelterNeverHitsCreeper", "shelterReportsDisplacement", "shelterBed", "shelterBedSeal", "shelterBedZombie").contains(only),
            "unknown GameTest case: " + only);
        if (only.isEmpty() || only.equals("shelter") || only.equals("shelterSealsAgainstZombie")) shelterSealsAgainstZombie(context, server, body);
        if (only.isEmpty() || only.equals("shelter") || only.equals("shelterRefusesInsufficientBlocks")) shelterRefusesInsufficientBlocks(context, server, body);
        if (only.isEmpty() || only.equals("shelter") || only.equals("shelterHandlesOccupiedWallTruthfully")) shelterHandlesOccupiedWallTruthfully(context, server, body);
        if (only.isEmpty() || only.equals("shelter") || only.equals("shelterFillsOnlyTunnelOpenings")) shelterFillsOnlyTunnelOpenings(context, server, body);
        if (only.isEmpty() || only.equals("shelter") || only.equals("shelterLookOutClosesHeadPort")) shelterLookOutClosesHeadPort(context, server, body);
        if (only.isEmpty() || only.equals("shelter") || only.equals("shelterNeverHitsCreeper")) shelterNeverHitsCreeper(context, server, body);
        if (only.isEmpty() || only.equals("shelter") || only.equals("shelterReportsDisplacement")) shelterReportsDisplacement(context, server, body);
        if (only.isEmpty() || only.equals("shelter") || only.equals("shelterBed") || only.equals("shelterBedSeal")) shelterBedSeal(context, server, body, false);
        if (only.isEmpty() || only.equals("shelter") || only.equals("shelterBed") || only.equals("shelterBedZombie")) shelterBedSeal(context, server, body, true);
        // Give the later cases the world they were written for.
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("time set day");
        server.runCommand("gamerule minecraft:natural_health_regeneration true");
        server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        context.waitFor(client -> client.player.getHealth() == 20, 200);
    }

    private static void threatFacts(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty easy");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        // An ordinary creeper three blocks away walks up and starts to swell by itself.
        server.runCommand("summon minecraft:creeper " + (X + 6) + ".5 " + Y + " " + (Z + 4) + ".5 {PersistenceRequired:1b}");
        // body.state() waits ticks, so it is polled here on the test thread.
        boolean swelling = false;
        JsonObject seen = null;
        for (int tick = 0; tick < 200 && !swelling; tick++) {
            seen = body.state();
            if (seen.has("entities")) for (var raw : seen.getAsJsonArray("entities")) {
                JsonObject entity = raw.getAsJsonObject();
                if (entity.has("type") && entity.get("type").getAsString().endsWith("creeper")
                    && entity.has("swelling") && entity.get("swelling").getAsBoolean()) swelling = true;
            }
            if (!swelling) context.waitTick();
        }
        server.runCommand("kill @e[type=creeper]");
        check(swelling, "a creeper next to the Body was not reported swelling: " + seen);
        server.runCommand("kill @e[type=creeper]");
        server.runCommand("summon minecraft:zombie " + (X + 5) + ".5 " + Y + " " + (Z + 4) + ".5 {PersistenceRequired:1b}");
        context.waitFor(client -> client.player.getHealth() < 20, 400);
        JsonObject state = body.state();
        check(state.has("hurt_source"), "damage event did not reach Body state: " + state);
        check("zombie".equals(state.getAsJsonObject("hurt_source").get("type").getAsString()),
            "hurt source was not the zombie: " + state);
        // A polar bear with its cub near is not a threat on that trigger alone; once it
        // strikes the Body, the creature that struck is.
        server.runCommand("kill @e[type=!player]");
        server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        server.runCommand("summon minecraft:polar_bear " + (X + 5) + ".5 " + Y + " " + (Z + 4) + ".5 {NoAI:1b,PersistenceRequired:1b,Tags:[\"bear\"]}");
        server.runCommand("summon minecraft:polar_bear " + (X + 7) + ".5 " + Y + " " + (Z + 4) + ".5 {NoAI:1b,PersistenceRequired:1b,Age:-24000}");
        JsonObject calm = waitForEntity(context, body, "polar_bear", bear -> bear.has("turning_condition_holds_now")
            && bear.get("turning_condition_holds_now").getAsBoolean() && bear.has("closing_speed"));
        check(!calm.get("hostile").getAsBoolean() && !calm.has("closing_in"), "a bear by its cub, before any blow: " + calm);
        // Past the hurt cooldown of the zombie's blow, or the server refuses the damage.
        context.waitTicks(30);
        server.runCommand("damage @p 1 minecraft:mob_attack by @e[tag=bear,limit=1]");
        JsonObject struck = waitForEntity(context, body, "polar_bear", bear -> bear.get("hostile").getAsBoolean());
        check(struck != null, "the bear that struck the Body is not hostile");
        System.out.println("MINEBOT_THREAT_FACTS PASS creeper_swelling=true hurt_source=zombie bear_hostile_after_blow " + state);
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        context.waitFor(client -> client.player.getHealth() == 20, 200);
    }

    /** The first entity of this type in the state that matches, polled up to 100 ticks; fails with the last state. */
    private static JsonObject waitForEntity(ClientGameTestContext context, BodyIpc body, String type,
                                            java.util.function.Predicate<JsonObject> matches) {
        JsonObject seen = null;
        for (int tick = 0; tick < 100; tick++) {
            seen = body.state();
            if (seen.has("entities")) for (var raw : seen.getAsJsonArray("entities")) {
                JsonObject entity = raw.getAsJsonObject();
                if (entity.has("type") && entity.get("type").getAsString().equals(type) && entity.has("health")
                    && entity.get("health").getAsDouble() > 0 && matches.test(entity)) return entity;
            }
            context.waitTick();
        }
        throw new AssertionError("no " + type + " matched in " + (seen == null ? null : seen.get("entities")));
    }

    private static final BlockPos SHELTER_CENTER = new BlockPos(X + 3, Y, Z + 4);

    private static void shelterScene(ClientGameTestContext context, TestServerContext server, int blocks) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("time set midnight");
        server.runCommand("gamerule minecraft:natural_health_regeneration false");
        server.runCommand("clear @p");
        server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        server.runCommand("give @p minecraft:cobblestone " + blocks);
        server.runCommand("tp @p " + (SHELTER_CENTER.getX() + 0.5) + " " + Y + " " + (SHELTER_CENTER.getZ() + 0.5));
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().equals(SHELTER_CENTER)
            && countItem(client, "cobblestone") == blocks && client.player.getHealth() == 20, 400);
        // Wait for the client's version of the cleared arena, not just its inventory.
        context.waitFor(client -> client.level.getBlockState(SHELTER_CENTER.above(2)).isAir()
            && client.level.getBlockState(SHELTER_CENTER.north()).isAir(), 200);
    }

    private static void shelterZombie(ClientGameTestContext context, TestServerContext server, BlockPos pos, boolean noAi) {
        server.runCommand("difficulty easy");
        server.runCommand("summon minecraft:zombie " + (pos.getX() + 0.5) + " " + pos.getY() + " " + (pos.getZ() + 0.5)
            + " {Silent:1b,PersistenceRequired:1b" + (noAi ? ",NoAI:1b" : "") + "}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
            entity -> entity.getType() == net.minecraft.world.entity.EntityType.ZOMBIE && entity.isAlive()).isEmpty(), 200);
    }

    /**
     * The Body beside its own bed in a 1x2 nook walled at feet level: the bed
     * is the west feet wall, and the only block the cell above it can be
     * placed against. Seals there failed on the bed cell again and again, the
     * bed unbroken and nothing placed above it. With a zombie: no AI while
     * the shell goes up, then ten seconds with AI.
     */
    private static void shelterBedSeal(ClientGameTestContext context, TestServerContext server, BodyIpc body, boolean zombie) {
        String name = zombie ? "shelterBedZombie" : "shelterBedSeal";
        shelterScene(context, server, 16);
        BlockPos foot = SHELTER_CENTER.west(), head = foot.west();
        server.runCommand(fill(head.getX() - 1, Y, foot.getZ() - 1, foot.getX(), Y, foot.getZ() + 1, "stone"));
        server.runCommand("setblock " + foot.getX() + " " + Y + " " + foot.getZ() + " minecraft:brown_bed[facing=west,part=foot]");
        server.runCommand("setblock " + head.getX() + " " + Y + " " + head.getZ() + " minecraft:brown_bed[facing=west,part=head]");
        context.waitFor(client -> client.level.getBlockState(foot).getBlock() instanceof net.minecraft.world.level.block.BedBlock
            && client.level.getBlockState(head).getBlock() instanceof net.minecraft.world.level.block.BedBlock, 200);
        BlockPos mobAt = SHELTER_CENTER.east(3);
        if (zombie) shelterZombie(context, server, mobAt, true);
        JsonObject terminal = body.command("shelterInPlace", new JsonObject(), 1200);
        check("completed".equals(terminal.get("status").getAsString()) && "shelter_sealed".equals(terminal.get("reason").getAsString()),
            "the seal beside the bed ended " + terminal.get("status") + " " + terminal.get("reason") + " blocked "
                + terminal.get("blocked_cells") + " open " + terminal.get("open_cells"));
        check(terminal.getAsJsonArray("open_cells").isEmpty(), "sealed with open cells " + terminal.get("open_cells"));
        check("brown_bed".equals(block(server, foot)) && "brown_bed".equals(block(server, head)),
            "the bed is gone: " + block(server, foot) + " " + block(server, head));
        boolean above = server.computeOnServer(s -> s.overworld().getBlockState(foot.above()).isCollisionShapeFullBlock(s.overworld(), foot.above()));
        check(above, "the cell above the bed is " + block(server, foot.above()));
        java.util.List<BlockPos> open = server.computeOnServer(s -> envelope().stream().filter(pos -> !pos.equals(foot)
            && !s.overworld().getBlockState(pos).isCollisionShapeFullBlock(s.overworld(), pos)).toList());
        check(open.isEmpty(), "the server shell has open cells " + open);
        String detail = "";
        if (zombie) {
            float health = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getHealth());
            server.runCommand("data merge entity @e[type=minecraft:zombie,limit=1] {NoAI:0b}");
            long until = server.computeOnServer(s -> s.overworld().getGameTime()) + 200;
            for (int i = 0; i < 2000 && server.computeOnServer(s -> s.overworld().getGameTime()) < until; i++) {
                context.waitTick();
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getHealth());
                check(now == health, "the zombie reached the Body beside the bed: health " + health + " -> " + now);
            }
            check(server.computeOnServer(s -> s.overworld().getGameTime()) >= until, "the server did not run ten seconds");
            net.minecraft.world.phys.Vec3 at = server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
                net.minecraft.world.entity.monster.zombie.Zombie.class, new net.minecraft.world.phys.AABB(SHELTER_CENTER).inflate(16))
                .stream().filter(entity -> entity.isAlive() && !entity.isNoAi()).map(entity -> entity.position()).findFirst().orElse(null));
            check(at != null, "the zombie vanished or kept no AI");
            BlockPos cell = BlockPos.containing(at);
            check(!cell.equals(SHELTER_CENTER) && !cell.equals(SHELTER_CENTER.above()), "the zombie is inside the shell at " + at);
            detail = " zombie_after_10s=" + cell.toShortString() + " health=" + health;
        }
        System.out.println("MINEBOT_SHELTER PASS " + name + " bed=" + block(server, foot) + " above_bed=" + block(server, foot.above())
            + detail + " " + terminal.get("reason") + " placed_open=" + terminal.get("open_cells"));
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
    }

    private static java.util.List<BlockPos> envelope() {
        java.util.List<BlockPos> cells = new java.util.ArrayList<>();
        cells.add(SHELTER_CENTER.below());
        cells.add(SHELTER_CENTER.above(2));
        for (net.minecraft.core.Direction side : new net.minecraft.core.Direction[]{net.minecraft.core.Direction.NORTH,
            net.minecraft.core.Direction.EAST, net.minecraft.core.Direction.SOUTH, net.minecraft.core.Direction.WEST}) {
            cells.add(SHELTER_CENTER.relative(side));
            cells.add(SHELTER_CENTER.above().relative(side));
        }
        return cells;
    }

    private static java.util.List<BlockPos> openServerCells(TestServerContext server) {
        return server.computeOnServer(s -> envelope().stream().filter(pos -> !s.overworld().getBlockState(pos)
            .isCollisionShapeFullBlock(s.overworld(), pos)).toList());
    }

    private static void shelterResultMatchesServer(TestServerContext server, JsonObject terminal) {
        java.util.Set<BlockPos> stated = new java.util.HashSet<>();
        for (var raw : terminal.getAsJsonArray("open_cells")) {
            JsonArray p = raw.getAsJsonArray();
            stated.add(new BlockPos(p.get(0).getAsInt(), p.get(1).getAsInt(), p.get(2).getAsInt()));
        }
        check(stated.equals(new java.util.HashSet<>(openServerCells(server))), "open cells disagree with the server: " + terminal);
        check("completed".equals(terminal.get("status").getAsString()) == stated.isEmpty(), "shelter status disagrees with its holes: " + terminal);
    }

    private static void shelterSealsAgainstZombie(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        shelterScene(context, server, 16);
        shelterZombie(context, server, SHELTER_CENTER.south(5), false);
        JsonObject terminal = body.command("shelterInPlace", new JsonObject(), 1200);
        shelterResultMatchesServer(server, terminal);
        check("completed".equals(terminal.get("status").getAsString()), "shelter did not seal: " + terminal);
        float health = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getHealth());
        long until = server.computeOnServer(s -> s.overworld().getGameTime()) + 100;
        for (int i = 0; i < 1000 && server.computeOnServer(s -> s.overworld().getGameTime()) < until; i++) {
            context.waitTick();
            float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getHealth());
            check(now == health, "zombie reached the enclosed Body: health " + health + " -> " + now);
        }
        check(server.computeOnServer(s -> s.overworld().getGameTime()) >= until, "server did not run the required five seconds");
        check(server.computeOnServer(s -> s.overworld().getEntitiesOfClass(net.minecraft.world.entity.monster.zombie.Zombie.class,
            new net.minecraft.world.phys.AABB(SHELTER_CENTER).inflate(16)).stream().anyMatch(entity -> entity.isAlive())), "zombie vanished during the shelter proof");
        System.out.println("MINEBOT_SHELTER PASS shelterSealsAgainstZombie server_shell=solid health_unchanged_server_ticks=100 " + terminal);
    }

    /** Standing off centre, the Body's own hitbox reached into a wall cell and the seal failed there. */
    private static void shelterSealsOffCentre(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        shelterScene(context, server, 16);
        server.runCommand("tp @p " + (SHELTER_CENTER.getX() + 0.88) + " " + Y + " " + (SHELTER_CENTER.getZ() + 0.15));
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().equals(SHELTER_CENTER)
            && client.player.getX() > SHELTER_CENTER.getX() + 0.8, 200);
        JsonObject terminal = body.command("shelterInPlace", new JsonObject(), 1200);
        shelterResultMatchesServer(server, terminal);
        check("completed".equals(terminal.get("status").getAsString()), "off-centre seal ended " + terminal);
        double x = context.computeOnClient(client -> client.player.getX());
        System.out.println("MINEBOT_SHELTER PASS shelterSealsOffCentre x=" + x + " " + terminal.get("reason"));
        server.runCommand("time set day");
    }

    /** In the dark with torches carried, dig_down ended out of bounds at once with nothing dug. */
    private static void digDownInTheDarkWithTorches(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X - 4, pz = Z + 10;
        server.runCommand(fill(px - 2, Y - 8, pz - 2, px + 2, Y + 3, pz + 2, "stone"));
        server.runCommand(fill(px, Y, pz, px, Y + 1, pz, "air"));
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        server.runCommand("give @p minecraft:torch 16");
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == px
            && countItem(client, "torch") == 16, 200);
        context.waitTicks(20);
        int light = context.computeOnClient(client -> Math.max(
            client.level.getBrightness(net.minecraft.world.level.LightLayer.BLOCK, client.player.blockPosition()),
            client.level.getBrightness(net.minecraft.world.level.LightLayer.SKY, client.player.blockPosition())));
        check(light <= 4, "the cell is not dark: light " + light);
        JsonObject params = new JsonObject();
        params.addProperty("target_y", Y - 5);
        JsonObject terminal = body.command("digDown", params, 1200);
        int y = context.computeOnClient(client -> client.player.blockPosition().getY());
        check("completed".equals(terminal.get("status").getAsString()) && y == Y - 5,
            "digDown in the dark with torches ended " + terminal.get("status") + " " + terminal.get("reason") + " at y " + y);
        System.out.println("MINEBOT_DIG PASS digDownInTheDarkWithTorches y=" + y + " torches_left="
            + context.computeOnClient(client -> countItem(client, "torch")));
    }

    /** Dark stone around a column at (px, pz), the Body in a 1x2 cell at Y, a pickaxe and 16 torches. */
    private static void darkShaftStart(ClientGameTestContext context, TestServerContext server, int px, int pz) {
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("difficulty easy");
        server.runCommand(fill(px - 6, Y - 14, pz - 6, px + 6, Y + 3, pz + 6, "stone"));
        server.runCommand(fill(px, Y, pz, px, Y + 1, pz, "air"));
    }

    private static void darkShaftKit(ClientGameTestContext context, TestServerContext server, int px, int pz) {
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        server.runCommand("give @p minecraft:torch 16");
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == px
            && countItem(client, "torch") == 16, 200);
        context.waitTicks(20);
    }

    /**
     * A skeleton cave 4 blocks under solid rock: dig_down to the cave floor
     * stops standing on the cave's ceiling, says the drop, the light and the
     * skeleton, and never falls into the pit.
     */
    private static void digDownStopsAboveCave(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 20, pz = Z + 20;
        darkShaftStart(context, server, px, pz);
        // Rock from Y - 1 to Y - 4; the cave open from Y - 8 to Y - 5.
        server.runCommand(fill(px - 4, Y - 8, pz - 4, px + 4, Y - 5, pz + 4, "air"));
        server.runCommand("summon minecraft:skeleton " + (px + 2) + ".5 " + (Y - 8) + " " + (pz + 2)
            + ".5 {NoAI:1b,PersistenceRequired:1b}");
        darkShaftKit(context, server, px, pz);
        JsonObject params = new JsonObject();
        params.addProperty("target_y", Y - 8);
        JsonObject terminal = body.command("digDown", params, 1200);
        context.waitTicks(20);
        int y = context.computeOnClient(client -> client.player.blockPosition().getY());
        float health = context.computeOnClient(client -> client.player.getHealth());
        JsonObject below = terminal.getAsJsonObject("cavity_below");
        check("dig_down_cavity_below".equals(terminal.get("reason").getAsString()) && below != null,
            "digDown over the cave ended " + terminal);
        check(y == Y - 3 && "stone".equals(block(server, new BlockPos(px, Y - 4, pz))) && health >= 20.0f,
            "the Body fell toward the cave: y " + y + ", ceiling " + block(server, new BlockPos(px, Y - 4, pz)) + ", health " + health);
        JsonObject light = below.getAsJsonObject("light");
        JsonObject kinds = below.getAsJsonObject("hostile_kinds");
        check(below.get("drop").getAsInt() == 5 && light.get("block").getAsInt() <= 4 && light.get("sky").getAsInt() == 0
            && below.get("hostile_count").getAsInt() >= 1 && kinds.has("skeleton"), "the cavity facts are wrong: " + below);
        System.out.println("MINEBOT_DIG PASS digDownStopsAboveCave y=" + y + " cavity=" + below);
    }

    /**
     * Solid rock with an ore's air pocket in the column: dig_down with
     * max_steps 5 goes down exactly 5 blocks in its own column, through the
     * pocket, lighting the shaft. Over a lit pit deeper than max_clear_fall
     * the next call stops with the floor whole.
     */
    private static void digDownMaxStepsInRock(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 20, pz = Z + 34;
        darkShaftStart(context, server, px, pz);
        // Two open cells at Y - 4, one in the column: a pocket, not a cave.
        server.runCommand(fill(px, Y - 4, pz, px + 1, Y - 4, pz, "air"));
        // A pit open from Y - 12 to Y - 7, walled and floored in glowstone.
        server.runCommand(fill(px - 2, Y - 13, pz - 2, px + 2, Y - 7, pz + 2, "glowstone"));
        server.runCommand(fill(px - 1, Y - 12, pz - 1, px + 1, Y - 7, pz + 1, "air"));
        darkShaftKit(context, server, px, pz);
        JsonObject params = new JsonObject();
        params.addProperty("target_y", Y - 12);
        params.addProperty("max_steps", 5);
        JsonObject terminal = body.command("digDown", params, 1200);
        context.waitTicks(10);
        double[] at = context.computeOnClient(client -> new double[] {client.player.getX(), client.player.getY(), client.player.getZ()});
        check("completed".equals(terminal.get("status").getAsString()) && "max_steps_reached".equals(terminal.get("reason").getAsString())
            && (int) Math.floor(at[1]) == Y - 5, "digDown max_steps 5 ended " + terminal.get("status") + " " + terminal.get("reason") + " at y " + at[1]);
        check(Math.abs(at[0] - (px + 0.5)) <= 0.3 && Math.abs(at[2] - (pz + 0.5)) <= 0.3,
            "the Body left its column: " + at[0] + "," + at[2]);
        int torches = terminal.has("torches_placed") ? terminal.get("torches_placed").getAsInt() : 0;
        check(torches >= 1, "no torch went down in the dark shaft: " + terminal);

        // Under it a glowstone-lit pit 6 deep: no cave, but too far to fall.
        JsonObject deeper = new JsonObject();
        deeper.addProperty("target_y", Y - 12);
        JsonObject lit = body.command("digDown", deeper, 1200);
        context.waitTicks(10);
        int y = context.computeOnClient(client -> client.player.blockPosition().getY());
        float health = context.computeOnClient(client -> client.player.getHealth());
        check("dig_down_fall_risk".equals(lit.get("reason").getAsString()) && lit.get("fall_clearance").getAsInt() == 7
            && y == Y - 5 && "stone".equals(block(server, new BlockPos(px, Y - 6, pz))) && health >= 20.0f,
            "digDown over the lit pit ended " + lit + " at y " + y + " health " + health);
        System.out.println("MINEBOT_DIG PASS digDownMaxStepsInRock y=" + at[1] + " torches=" + torches + " lit_pit=" + lit.get("reason"));
    }

    /** Hungry beside water, no fish ever reached the inventory. */
    private static void fishCatchesAFish(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        server.runCommand("time set day");
        server.runCommand("weather clear");
        server.runCommand("difficulty peaceful");
        // A pool five by five, one deep, set into the floor six blocks east.
        server.runCommand(fill(X + 6, Y - 1, Z + 2, X + 10, Y - 1, Z + 6, "water"));
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:fishing_rod 1");
        server.runCommand("tp @p " + X + ".5 " + Y + " " + (Z + 4) + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == X
            && countItem(client, "fishing_rod") == 1, 200);
        JsonObject params = new JsonObject();
        params.addProperty("count", 1);
        JsonObject terminal = body.command("fish", params, 4000);
        check("completed".equals(terminal.get("status").getAsString()) && terminal.has("caught")
            && terminal.getAsJsonObject("caught").size() > 0, "fish ended " + terminal);
        boolean lineIn = context.computeOnClient(client -> client.player.fishing == null);
        check(lineIn, "the line was left out after fishing");
        System.out.println("MINEBOT_FISH PASS fishCatchesAFish caught=" + terminal.get("caught") + " casts=" + terminal.get("casts")
            + " missed=" + terminal.get("casts_missed"));
        server.runCommand(fill(X + 6, Y - 1, Z + 2, X + 10, Y - 1, Z + 6, "stone"));
    }

    /** A walk down a dark tunnel lights it from the torches carried; a protection walk and a move_away, dark again, put none down. */
    private static void lightTheWalk(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int tz = Z + 16, from = X - 10, to = X + 14;
        server.runCommand(fill(from - 1, Y - 1, tz - 1, to + 1, Y + 2, tz + 1, "stone"));
        server.runCommand(fill(from, Y, tz, to, Y + 1, tz, "air"));
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:torch 16");
        server.runCommand("tp @p " + from + ".5 " + Y + " " + tz + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == from
            && countItem(client, "torch") == 16, 200);
        context.waitTicks(20);
        try {
            JsonObject lit = body.terminal(body.startObjective("near:" + to + ":" + Y + ":" + tz + ":0", 600), 640, () -> {});
            int placed = lit.has("torches_placed") ? lit.get("torches_placed").getAsInt() : 0;
            check("completed".equals(lit.get("status").getAsString()) && placed >= 2, "the dark walk ended " + lit);
            int carried = context.computeOnClient(client -> countItem(client, "torch"));
            check(carried == 16 - placed, carried + " torches carried after " + placed + " placed");
            // The torches go; the tunnel is dark again for the walk back.
            server.runCommand(fill(from, Y, tz, to, Y + 1, tz, "air"));
            context.waitTicks(20);
            JsonObject extra = new JsonObject();
            extra.addProperty("scope_exempt", true);
            JsonObject fled = body.terminal(body.startObjective("near:" + from + ":" + Y + ":" + tz + ":0", 600, extra), 640, () -> {});
            check("completed".equals(fled.get("status").getAsString()) && !fled.has("torches_placed"),
                "the protection walk ended " + fled);
            JsonObject flight = new JsonObject();
            flight.addProperty("flight", true);
            JsonObject away = new JsonObject();
            away.add("navigation", flight);
            JsonObject moved = body.terminal(body.startObjective("near:" + to + ":" + Y + ":" + tz + ":0", 600, away), 640, () -> {});
            check("completed".equals(moved.get("status").getAsString()) && !moved.has("torches_placed"),
                "the move_away walk ended " + moved);
            System.out.println("MINEBOT_LIGHT PASS lightTheWalk placed=" + placed + " cells=" + lit.get("torch_cells"));
        } finally {
            server.runCommand(fill(from - 1, Y - 1, tz - 1, to + 1, Y + 2, tz + 1, "air"));
            server.runCommand("tp @p " + X + ".5 " + Y + " " + Z + ".5");
        }
    }

    /**
     * A flooded room under a stone ceiling with one air pocket above the water
     * (and, with a ledge, a dry step beside the pocket). go_to_surface reaches
     * the pocket and stays at the air, or climbs onto the ledge; it never dives
     * on under water.
     */
    private static void swimToAirPocket(ClientGameTestContext context, TestServerContext server, BodyIpc body, boolean ledge) {
        arena(server);
        server.runCommand("difficulty peaceful");
        server.runCommand(fill(X + 1, Y, Z + 1, X + 7, Y + 6, Z + 5, "stone"));
        server.runCommand(fill(X + 2, Y, Z + 2, X + 4, Y + 2, Z + 4, "water"));
        server.runCommand(fill(X + 4, Y + 3, Z + 3, X + 4, Y + 4, Z + 3, "air"));
        if (ledge) server.runCommand(fill(X + 5, Y + 3, Z + 3, X + 5, Y + 4, Z + 3, "air"));
        server.runCommand("clear @p");
        server.runCommand("tp @p " + (X + 2) + ".5 " + Y + " " + (Z + 3) + ".5");
        context.waitFor(client -> client.player.blockPosition().getX() == X + 2 && client.player.isInWater(), 200);
        try {
            JsonObject terminal = body.command("ascend", new JsonObject(), 1200);
            String reason = terminal.has("reason") ? terminal.get("reason").getAsString() : "";
            int air = context.computeOnClient(client -> client.player.getAirSupply());
            BlockPos feet = context.computeOnClient(client -> client.player.blockPosition());
            if (ledge) {
                check(feet.getX() == X + 5 && feet.getY() == Y + 3, "did not climb onto the ledge: feet " + feet + " " + terminal);
                check("failed".equals(terminal.get("status").getAsString()) && "dry_ground_below_surface".equals(reason)
                    && terminal.has("dry_exit"), "covered ledge reported as the surface: " + terminal);
            } else {
                check("completed".equals(terminal.get("status").getAsString()) && "air_reached_no_dry_ground".equals(reason) && feet.getX() == X + 4 && air >= 280,
                    "did not stay at the air pocket: feet " + feet + " air " + air + " " + terminal);
            }
            System.out.println("MINEBOT_SWIM PASS " + (ledge ? "swimOntoLedge" : "swimToAirPocket") + " reason=" + reason + " feet=" + feet + " air=" + air);
        } finally {
            server.runCommand(fill(X + 1, Y, Z + 1, X + 7, Y + 6, Z + 5, "air"));
            server.runCommand("tp @p " + X + ".5 " + Y + " " + Z + ".5");
        }
    }

    /** The frame says the nearest lava and water source, which the world record keeps. */
    private static void liquidsAreSeen(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        server.runCommand("difficulty peaceful");
        BlockPos lava = new BlockPos(X + 9, Y - 1, Z + 4), water = new BlockPos(X - 7, Y - 1, Z + 4);
        BlockPos bricks = new BlockPos(X + 12, Y, Z + 4), frame = new BlockPos(X - 10, Y, Z + 4), box = new BlockPos(X + 3, Y, Z + 7);
        server.runCommand("setblock " + lava.getX() + " " + lava.getY() + " " + lava.getZ() + " minecraft:lava");
        server.runCommand("setblock " + water.getX() + " " + water.getY() + " " + water.getZ() + " minecraft:water");
        server.runCommand("setblock " + bricks.getX() + " " + bricks.getY() + " " + bricks.getZ() + " minecraft:nether_bricks");
        server.runCommand("setblock " + frame.getX() + " " + frame.getY() + " " + frame.getZ() + " minecraft:end_portal_frame");
        server.runCommand("setblock " + box.getX() + " " + box.getY() + " " + box.getZ() + " minecraft:chest");
        server.runCommand("tp @p " + X + ".5 " + Y + " " + (Z + 4) + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == X, 200);
        // The scan runs every 40 game ticks.
        context.waitTicks(60);
        JsonObject state = body.state();
        check(state.has("lava_seen") && state.has("water_seen"), "no liquids in the frame: lava_seen=" + state.get("lava_seen")
            + " water_seen=" + state.get("water_seen"));
        JsonArray seenLava = state.getAsJsonArray("lava_seen"), seenWater = state.getAsJsonArray("water_seen");
        check(seenLava.get(0).getAsInt() == lava.getX() && seenLava.get(1).getAsInt() == lava.getY() && seenLava.get(2).getAsInt() == lava.getZ(),
            "lava seen at " + seenLava + ", placed at " + lava);
        check(seenWater.get(0).getAsInt() == water.getX() && seenWater.get(2).getAsInt() == water.getZ(),
            "water seen at " + seenWater + ", placed at " + water);
        // The same read says the nearest block of each kind of place: a fortress by its bricks, an end portal frame, a chest.
        JsonObject structures = state.getAsJsonObject("structures_seen");
        for (var placed : java.util.Map.of("fortress", bricks, "end_portal", frame, "chest", box).entrySet()) {
            JsonArray seen = structures == null ? null : structures.getAsJsonArray(placed.getKey());
            check(seen != null && seen.get(0).getAsInt() == placed.getValue().getX() && seen.get(1).getAsInt() == placed.getValue().getY()
                && seen.get(2).getAsInt() == placed.getValue().getZ(), placed.getKey() + " seen at " + seen + ", placed at " + placed.getValue());
        }
        System.out.println("MINEBOT_M2 PASS liquidsAreSeen lava=" + seenLava + " water=" + seenWater + " structures=" + structures);
        server.runCommand("setblock " + lava.getX() + " " + lava.getY() + " " + lava.getZ() + " minecraft:stone");
        server.runCommand("setblock " + water.getX() + " " + water.getY() + " " + water.getZ() + " minecraft:stone");
        for (BlockPos placed : new BlockPos[] {bricks, frame, box}) {
            server.runCommand("setblock " + placed.getX() + " " + placed.getY() + " " + placed.getZ() + " minecraft:air");
        }
    }

    private static void shelterRefusesInsufficientBlocks(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        shelterScene(context, server, 3);
        JsonObject terminal = body.command("shelterInPlace", new JsonObject(), 1200);
        check("not_enough_blocks".equals(terminal.get("reason").getAsString()), "short inventory ended " + terminal);
        check(terminal.get("blocks_needed").getAsInt() == 10 && terminal.get("blocks_held").getAsInt() == 3, "wrong material count: " + terminal);
        check(countItem(context, "cobblestone") == 3 && openServerCells(server).size() == 9
            && "air".equals(block(server, SHELTER_CENTER.above(2).north())), "short inventory changed the world: " + terminal);
        check(terminal.get("world_edit_count").getAsInt() == 0, "refusal emitted edits: " + terminal);
        System.out.println("MINEBOT_SHELTER PASS shelterRefusesInsufficientBlocks placed=0 " + terminal);
    }

    private static void shelterHandlesOccupiedWallTruthfully(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        shelterScene(context, server, 16);
        BlockPos occupied = SHELTER_CENTER.north();
        shelterZombie(context, server, occupied, true);
        JsonObject terminal = body.command("shelterInPlace", new JsonObject(), 1200);
        check(terminal.get("attacks").getAsInt() == 1, "wall blocker did not receive exactly one attack: " + terminal);
        check(server.computeOnServer(s -> s.overworld().getEntitiesOfClass(net.minecraft.world.entity.monster.zombie.Zombie.class,
            new net.minecraft.world.phys.AABB(SHELTER_CENTER).inflate(16)).stream().anyMatch(z -> z.getHealth() < 20)), "the reported hit did no server damage");
        shelterResultMatchesServer(server, terminal);
        if (!"completed".equals(terminal.get("status").getAsString())) {
            check("shelter_unsealable".equals(terminal.get("reason").getAsString()), "occupied wall ended " + terminal);
            boolean named = false;
            for (var raw : terminal.getAsJsonArray("blocked_cells")) {
                JsonObject cell = raw.getAsJsonObject();
                if (cell.getAsJsonArray("pos").toString().equals("[" + occupied.getX() + "," + occupied.getY() + "," + occupied.getZ() + "]")
                    && cell.has("mob") && cell.get("mob").getAsString().equals("zombie")) named = true;
            }
            check(named, "unsealable result did not name the occupied cell and zombie: " + terminal);
        }
        System.out.println("MINEBOT_SHELTER PASS shelterHandlesOccupiedWallTruthfully attacks=1 result_matches_server=true " + terminal);
    }

    private static void shelterFillsOnlyTunnelOpenings(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        shelterScene(context, server, 16);
        BlockPos c = SHELTER_CENTER;
        server.runCommand(fill(c.getX() - 2, Y, c.getZ() - 2, c.getX() + 2, Y + 3, c.getZ() + 2, "stone"));
        server.runCommand(fill(c.getX(), Y, c.getZ() - 2, c.getX(), Y + 1, c.getZ() + 2, "air"));
        context.waitFor(client -> client.level.getBlockState(c.above(2)).is(net.minecraft.world.level.block.Blocks.STONE)
            && client.level.getBlockState(c.north()).isAir(), 200);
        JsonObject terminal = body.command("shelterInPlace", new JsonObject(), 1200);
        shelterResultMatchesServer(server, terminal);
        check("completed".equals(terminal.get("status").getAsString()), "tunnel did not seal: " + terminal);
        check(terminal.get("blocks_needed").getAsInt() == 4 && countItem(context, "cobblestone") == 12, "tunnel used blocks for existing walls: " + terminal);
        check("stone".equals(block(server, c.east())) && "stone".equals(block(server, c.west()))
            && "stone".equals(block(server, c.above(2))) && terminal.get("world_edit_count").getAsInt() == 4, "tunnel changed existing stone: " + terminal);
        System.out.println("MINEBOT_SHELTER PASS shelterFillsOnlyTunnelOpenings placed=4 existing_stone_unchanged=true " + terminal);
    }

    private static void shelterLookOutClosesHeadPort(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        shelterScene(context, server, 16);
        shelterZombie(context, server, SHELTER_CENTER.south(5), true);
        JsonObject sealed = body.command("shelterInPlace", new JsonObject(), 1200);
        check("completed".equals(sealed.get("status").getAsString()), "port fixture did not seal: " + sealed);
        // Default side faces the last observed hostile; no side argument here.
        JsonObject terminal = body.command("shelterInPlace", params("action", "look_out"), 1600);
        check("completed".equals(terminal.get("status").getAsString()), "look_out ended " + terminal);
        boolean seen = false;
        for (var raw : terminal.getAsJsonArray("seen")) {
            JsonObject entity = raw.getAsJsonObject();
            if (entity.get("type").getAsString().equals("zombie") && Math.abs(entity.get("distance").getAsDouble() - 5.0) < 0.1) seen = true;
        }
        check(seen, "the port did not report the zombie five blocks away: " + terminal);
        check(terminal.getAsJsonArray("port").toString().equals("[" + SHELTER_CENTER.getX() + "," + (Y + 1) + "," + (SHELTER_CENTER.getZ() + 1) + "]"), "wrong port: " + terminal);
        check("cobblestone".equals(block(server, SHELTER_CENTER.above().south()))
            && "cobblestone".equals(block(server, SHELTER_CENTER.south())) && terminal.get("port_closed").getAsBoolean(), "head port was not resealed: " + terminal);
        check(openServerCells(server).isEmpty(), "look_out left a hole in the server shell");
        System.out.println("MINEBOT_SHELTER PASS shelterLookOutClosesHeadPort seen=zombie distance=5 port_closed=true feet_unchanged=true " + terminal);
    }

    private static void shelterNeverHitsCreeper(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        shelterScene(context, server, 16);
        server.runCommand("difficulty easy");
        server.runCommand("summon minecraft:creeper " + (SHELTER_CENTER.getX() + 0.5) + " " + Y + " " + (SHELTER_CENTER.getZ() - 0.5) + " {NoAI:1b,PersistenceRequired:1b}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(4), entity -> entity instanceof net.minecraft.world.entity.monster.Creeper).isEmpty(), 200);
        context.waitTicks(6);
        JsonObject preview = body.state().getAsJsonObject("shelter");
        check(preview.has("reason") && "shelter_unsealable".equals(preview.get("reason").getAsString()),
            "the occupied wall was missing from the seal preview: " + preview);
        JsonObject terminal = body.command("shelterInPlace", new JsonObject(), 1200);
        check("shelter_unsealable".equals(terminal.get("reason").getAsString()) && terminal.get("attacks").getAsInt() == 0, "creeper was struck: " + terminal);
        shelterResultMatchesServer(server, terminal);
        System.out.println("MINEBOT_SHELTER PASS shelterNeverHitsCreeper attacks=0 " + terminal);
    }

    private static void shelterReportsDisplacement(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        shelterScene(context, server, 16);
        String actionId = body.startCommand("shelterInPlace", new JsonObject(), 1200);
        context.waitTicks(4);
        server.runCommand("tp @p " + (SHELTER_CENTER.getX() + 3.5) + " " + Y + " " + (SHELTER_CENTER.getZ() + 0.5));
        JsonObject terminal = body.awaitCommand(actionId, 1200);
        check("displaced".equals(terminal.get("reason").getAsString()), "displacement ended " + terminal);
        check(Math.floor(terminal.getAsJsonArray("position").get(0).getAsDouble()) == SHELTER_CENTER.getX() + 3, "displacement omitted actual position: " + terminal);
        context.waitTicks(20);
        check(context.computeOnClient(client -> client.player.blockPosition().getX()) == SHELTER_CENTER.getX() + 3, "shelter walked back by itself");
        System.out.println("MINEBOT_SHELTER PASS shelterReportsDisplacement no_walk_back=true " + terminal);
    }

    // Free movement: going up or down, out of a hole or to a point behind a
    // wall is as simple as walking.

    /** The free-movement cases; "freeBody" runs them all and fails if any failed. */
    private static final java.util.List<String> FREE_BODY_CASES = java.util.List.of(
        "freeBodyBoxedMoveTo", "freeBodyGoToSurface", "freeBodySurfaceBeyondScan", "freeBodyPillarDown",
        "freeBodyDigDown", "freeBodyDigUp", "freeBodyMoveAwayBoxed", "freeBodyEngageBehindWall", "freeBodyEngageFromSealedCell");

    private static final String[] SUFFOCATE_CASES = {"suffocateGravelColumn", "suffocateHeadInStone", "suffocateSandDuringWork",
        "suffocateShelterOverGravel"};
    // West of the arena's far corner, clear of the other cases' fixtures.
    private static final int SF_X = X + 10, SF_Z = Z + 8;

    /**
     * A block in the Body's head cell. Bodies died of it in long runs: gravel
     * fell onto them in a shaft or a cave, into the very cells they stood in,
     * and nothing in the Body said so or got them out. The state names the
     * blocks the Body is inside; digOut breaks them, with the tool in the bag
     * that breaks them fastest, until head and feet are in air.
     */
    private static final String[] EXPOSURE_CASES = {"exposureZombieRoundWall", "exposureCreeperInHole", "exposureSkeletonNoSight",
        "exposureManyMobs", "exposureSealedHere", "exposureClaimArrived", "exposureClaimPlaced", "exposureClaimSealed",
        "exposurePillarStillShot", "exposurePostureSet", "exposureDropPushed", "exposureStrikeTable", "exposureArrowInFlight", "exposureSupposed",
        "exposureSealedPocket", "exposurePartStrikes", "exposureHillBeforeSight", "exposureHangingLanding", "exposureCaveApart",
        "exposureCaveOpen", "exposureRespawnHere", "exposureCreeperWorstBlast"};

    /**
     * Who can reach the Body, by the one walk model: each
     * case lays out walls, a pit or a box round a still creature and reads
     * the exposure of cells by world_read scope exposure and the state's
     * exposure_here. Every case prints its outcome; the group fails at the end.
     */
    private static void exposureCases(ClientGameTestContext context, TestServerContext server, BodyIpc body, String only) {
        java.util.List<String> failed = new java.util.ArrayList<>();
        for (String name : EXPOSURE_CASES) {
            if (!only.equals("exposure") && !only.equals(name)) continue;
            try {
                instinctReset(context, server);
                server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
                server.runCommand("difficulty normal");
                String detail = switch (name) {
                    case "exposureZombieRoundWall" -> exposureZombieRoundWall(context, server, body);
                    case "exposureCreeperInHole" -> exposureCreeperInHole(context, server, body);
                    case "exposureSkeletonNoSight" -> exposureSkeletonNoSight(context, server, body);
                    case "exposureManyMobs" -> exposureManyMobs(context, server, body);
                    case "exposureSealedHere" -> exposureSealedHere(context, server, body);
                    case "exposureClaimArrived" -> exposureClaimArrived(context, server, body);
                    case "exposureClaimPlaced" -> exposureClaimPlaced(context, server, body);
                    case "exposureClaimSealed" -> exposureClaimSealed(context, server, body);
                    case "exposurePillarStillShot" -> exposurePillarStillShot(context, server, body);
                    case "exposurePostureSet" -> exposurePostureSet(context, server, body);
                    case "exposureDropPushed" -> exposureDropPushed(context, server, body);
                    case "exposureStrikeTable" -> exposureStrikeTable(context, server, body);
                    case "exposureArrowInFlight" -> exposureArrowInFlight(context, server, body);
                    case "exposureSupposed" -> exposureSupposed(context, server, body);
                    case "exposureSealedPocket" -> exposureSealedPocket(context, server, body);
                    case "exposurePartStrikes" -> exposurePartStrikes(context, server, body);
                    case "exposureHillBeforeSight" -> exposureHillBeforeSight(context, server, body);
                    case "exposureHangingLanding" -> exposureHangingLanding(context, server, body);
                    case "exposureCaveApart" -> exposureCaveApart(context, server, body);
                    case "exposureCaveOpen" -> exposureCaveOpen(context, server, body);
                    case "exposureRespawnHere" -> exposureRespawnHere(context, server, body);
                    case "exposureCreeperWorstBlast" -> exposureCreeperWorstBlast(context, server, body);
                    default -> throw new AssertionError("unknown case " + name);
                };
                System.out.println("MINEBOT_EXPOSURE PASS " + name + " " + detail);
            } catch (AssertionError | RuntimeException error) {
                failed.add(name);
                System.out.println("MINEBOT_EXPOSURE FAIL " + name + " " + error.getMessage());
            } finally {
                server.runCommand("difficulty peaceful");
                server.runCommand("kill @e[type=!player]");
                server.runCommand(fill(X + 6, Y - 10, Z, X + 12, Y - 2, Z + 6, "air"));
                arena(server);
                context.waitTicks(10);
            }
        }
        check(failed.isEmpty(), "exposure cases failed: " + failed);
    }

/**
     * What the sampling costs on the render thread: thirty creatures (twenty
     * zombies, five skeletons, five creepers) round the Body on open ground
     * 49 blocks across, sampled every five ticks.
     */
    private static String exposureManyMobs(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand(fill(X - 20, Y - 1, Z - 20, X + 28, Y - 1, Z + 28, "stone"));
        try {
            standAt(context, server, new BlockPos(X + 4, Y, Z + 4));
            java.util.Random random = new java.util.Random(7);
            String[] kinds = {"zombie", "skeleton", "creeper"};
            for (int i = 0; i < 30; i++) {
                String kind = kinds[i < 20 ? 0 : i < 25 ? 1 : 2];
                int x = X + 4 + random.nextInt(37) - 18, z = Z + 4 + random.nextInt(37) - 18;
                server.runCommand("summon minecraft:" + kind + " " + x + ".5 " + Y + " " + z + ".5 {NoAI:1b,PersistenceRequired:1b}");
            }
            context.waitTicks(20);
            double most = 0.0, sum = 0.0;
            int samples = 0;
            JsonObject last = null;
            for (int i = 0; i < 10; i++) {
                context.waitTicks(5);
                JsonObject cost = body.state().getAsJsonObject("exposure_cost");
                last = cost;
                double ms = cost.get("ms").getAsDouble();
                most = Math.max(most, ms);
                sum += ms;
                samples++;
            }
            System.out.println("[exposure-cost] " + last);
            check(last.get("sources").getAsInt() >= 25, "the creatures are all walked out: " + last);
            check(most < 20.0, "the render thread spends under 20 ms a sampling with thirty creatures: most " + most + ", last " + last);
            check(last.get("by_line").getAsInt() <= 15 && !last.has("error"),
                "most creatures are walked out, off the render thread: " + last);
            return "mean " + Math.round(sum / samples * 100.0) / 100.0 + " ms, most " + most + " ms, last " + last;
        } finally {
            server.runCommand("kill @e[type=!player]");
            server.runCommand(fill(X - 20, Y - 1, Z - 20, X + 28, Y - 1, Z + 28, "air"));
        }
    }

/**
     * Walled in as shelterInPlace walls it, a zombie four off cannot reach
     * the Body, a creeper two off never sees it and does not swell; one
     * already swelling still blows, through the walls, for less.
     */
    private static String exposureSealedHere(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos here = new BlockPos(X + 3, Y, Z + 4);
        standAt(context, server, here);
        server.runCommand("summon minecraft:zombie " + (X + 7) + ".5 " + Y + " " + (Z + 4) + ".5 {NoAI:1b,PersistenceRequired:1b}");
        waitForKind(context, "zombie");
        context.waitTicks(15);
        JsonObject state = body.state();
        JsonObject open = state.getAsJsonObject("exposure_here"), sealed = state.getAsJsonObject("exposure_sealed_here");
        check(earliest(exposureSource(open, "melee")) < 10.0, "in the open the zombie reaches the Body: " + open);
        check(earliest(exposureSource(sealed, "melee")) == Double.POSITIVE_INFINITY, "walled in it does not: " + sealed);
        server.runCommand("kill @e[type=minecraft:zombie]");
        server.runCommand("summon minecraft:creeper " + (X + 1) + ".5 " + Y + " " + (Z + 4) + ".5 {NoAI:1b,PersistenceRequired:1b}");
        waitForKind(context, "creeper");
        context.waitTicks(15);
        JsonObject openBlast = exposureSource(exposureOf(body, here, false), "blast");
        JsonObject sealedBlast = exposureSource(exposureOf(body, here, true), "blast");
        check(earliest(openBlast) <= 2.0 && openBlast.get("health").getAsDouble() > 10.0, "in the open the creeper blows on the Body: " + openBlast);
        check(sealedBlast != null && earliest(sealedBlast) == Double.POSITIVE_INFINITY && "no_sight".equals(sealedBlast.get("why").getAsString()),
            "walled in it never sees the Body and does not swell: " + sealedBlast);
        server.runCommand("kill @e[type=minecraft:creeper]");
        server.runCommand("summon minecraft:creeper " + (X + 1) + ".5 " + Y + " " + (Z + 4) + ".5 {NoAI:1b,PersistenceRequired:1b,ignited:1b,Fuse:400s}");
        waitForKind(context, "creeper");
        context.waitTicks(15);
        JsonObject swelling = exposureSource(exposureOf(body, here, true), "blast");
        server.runCommand("kill @e[type=minecraft:creeper]");
        check(earliest(swelling) < 20.0 && swelling.get("health").getAsDouble() < openBlast.get("health").getAsDouble(),
            "one already swelling blows through the walls for less: " + swelling + " against " + openBlast);
        return "open blast " + openBlast.get("health") + ", sealed none (no_sight), swelling through walls " + swelling.get("health");
    }

    /**
     * In full iron, a creeper six off on open ground can walk up to the Body:
     * its blast is said as the worst of the stands it can blow from, not the
     * first one at the edge of its swell, so it takes at least the health the
     * Body has. Across a wall it can walk up to but never see past, it is not
     * said at that figure.
     */
    private static String exposureCreeperWorstBlast(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        String[][] armour = {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
            {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}};
        BlockPos here = new BlockPos(X + 3, Y, Z + 4);
        try {
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:" + piece[1]);
            standAt(context, server, here);
            context.waitFor(client -> client.player.getArmorValue() >= 15, 100);
            server.runCommand("summon minecraft:creeper " + (X + 9) + ".5 " + Y + " " + (Z + 4) + ".5 {NoAI:1b,PersistenceRequired:1b}");
            waitForKind(context, "creeper");
            context.waitTicks(15);
            double health = context.computeOnClient(client -> (double) client.player.getHealth());
            JsonObject open = exposureSource(exposureOf(body, here, false), "blast");
            check(open != null && earliest(open) < 10.0 && open.get("health").getAsDouble() >= health,
                "in full iron the creeper that can walk up to the Body blows for at least its health " + health + ": " + open);
            server.runCommand("kill @e[type=minecraft:creeper]");
            // A box of stone round the creeper, its near wall one block from the Body.
            BlockPos beside = new BlockPos(X + 6, Y, Z + 4);
            server.runCommand(fill(X + 7, Y - 1, Z + 2, X + 11, Y + 3, Z + 6, "stone"));
            server.runCommand(fill(X + 8, Y, Z + 3, X + 10, Y + 2, Z + 5, "air"));
            standAt(context, server, beside);
            server.runCommand("summon minecraft:creeper " + (X + 9) + ".5 " + Y + " " + (Z + 4) + ".5 {NoAI:1b,PersistenceRequired:1b}");
            waitForKind(context, "creeper");
            context.waitTicks(15);
            double now = context.computeOnClient(client -> (double) client.player.getHealth());
            JsonObject walled = exposureSource(exposureOf(body, beside, false), "blast");
            check(walled == null || earliest(walled) == Double.POSITIVE_INFINITY || walled.get("health").getAsDouble() < now,
                "across a wall it cannot see past, the blast is not said at the Body's whole health " + now + ": " + walled);
            return "open " + open.get("health") + " (health " + health + "), walled " + walled;
        } finally {
            server.runCommand("kill @e[type=minecraft:creeper]");
            server.runCommand(fill(X + 7, Y - 1, Z + 2, X + 11, Y + 3, Z + 6, "air"));
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:air");
        }
    }

    /**
     * Killed beside a zombie, the Body respawns across the arena: the
     * respawn's own state says who can reach the cell it stands in now, not
     * the cell it died in.
     */
    private static String exposureRespawnHere(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos died = new BlockPos(X + 1, Y, Z + 1), spawn = new BlockPos(X + 12, Y, Z + 10);
        standAt(context, server, died);
        server.runCommand("summon minecraft:zombie " + (X + 3) + ".5 " + Y + " " + (Z + 1) + ".5 {NoAI:1b,PersistenceRequired:1b}");
        waitForKind(context, "zombie");
        context.waitTicks(15);
        JsonObject before = body.state().getAsJsonObject("exposure_here");
        check(xyzOf(before.getAsJsonArray("cell")).equals(died), "before the death the Body's own cell is sampled: " + before);
        try {
            server.runCommand("spawnpoint @p " + spawn.getX() + " " + spawn.getY() + " " + spawn.getZ());
            server.runCommand("kill @p");
            body.bodyEvent("death", 100, () -> {});
            JsonObject respawned = body.bodyEvent("respawned", 400, () -> {}).getAsJsonObject("data");
            BlockPos feet = xyzOf(respawned.getAsJsonArray("position"));
            JsonObject here = respawned.getAsJsonObject("exposure_here");
            BlockPos cell = xyzOf(here.getAsJsonArray("cell"));
            check(!cell.equals(died) && cell.equals(feet),
                "the respawn's exposure is of the cell it stands in " + feet + ", not the death cell " + died + ": " + here);
            return "respawned at " + feet + ", exposure of " + cell;
        } finally {
            server.runCommand("spawnpoint @p " + (X + 3) + " " + Y + " " + (Z + 4));
            context.waitFor(client -> client.player != null && client.player.isAlive(), 400);
        }
    }

    private static BlockPos xyzOf(com.google.gson.JsonArray at) {
        return BlockPos.containing(at.get(0).getAsDouble(), at.get(1).getAsDouble(), at.get(2).getAsDouble());
    }

    /** A walk on flat ground ends with its claim checked: arrived, on firm ground in its goal. */
    private static String exposureClaimArrived(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        standAt(context, server, new BlockPos(X + 1, Y, Z + 4));
        JsonObject done = body.awaitCommand(body.startObjective("xz:" + (X + 8) + ":" + (Z + 4), 600), 700);
        JsonObject claim = done.has("claim_check") ? done.getAsJsonObject("claim_check") : null;
        check("completed".equals(done.get("status").getAsString()) && claim != null && "arrived".equals(claim.get("claim").getAsString())
            && claim.get("holds").getAsBoolean() && claim.getAsJsonObject("fact").get("firm_under").getAsBoolean(),
            "the walk says its arrival checked: " + claim + " in " + done.get("status") + " " + done.get("reason"));
        return claim.toString();
    }

    /** A block placed says its claim checked against the cell. */
    private static String exposureClaimPlaced(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        standAt(context, server, new BlockPos(X + 3, Y, Z + 4));
        server.runCommand("give @p minecraft:cobblestone 4");
        context.waitFor(client -> countItem(client, "cobblestone") == 4, 100);
        JsonObject place = new JsonObject();
        place.add("target", xyz(new BlockPos(X + 5, Y, Z + 4)));
        place.addProperty("block_type", "cobblestone");
        JsonObject placed = body.command("placeBlock", place, 300);
        JsonObject claim = placed.has("claim_check") ? placed.getAsJsonObject("claim_check") : null;
        check("completed".equals(placed.get("status").getAsString()) && claim != null && "placed".equals(claim.get("claim").getAsString())
            && claim.get("holds").getAsBoolean(), "the placement says its claim checked: " + claim + " in " + placed.get("status"));
        return claim.toString();
    }

    /**
     * A shelter sealed with a zombie five off holds: no one can reach the
     * Body inside. Sealed beside a creeper already swelling it does not, and
     * says what still reaches it.
     */
    private static String exposureClaimSealed(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        shelterScene(context, server, 16);
        server.runCommand("difficulty normal");
        server.runCommand("summon minecraft:zombie " + (SHELTER_CENTER.getX() + 5) + ".5 " + Y + " " + SHELTER_CENTER.getZ()
            + ".5 {NoAI:1b,PersistenceRequired:1b}");
        waitForKind(context, "zombie");
        JsonObject sealed = body.command("shelterInPlace", new JsonObject(), 1200);
        JsonObject claim = sealed.has("claim_check") ? sealed.getAsJsonObject("claim_check") : null;
        check("completed".equals(sealed.get("status").getAsString()) && claim != null && "sealed".equals(claim.get("claim").getAsString())
            && claim.get("holds").getAsBoolean(), "sealed from a zombie, the claim holds: " + claim + " in " + sealed.get("status") + " " + sealed.get("reason"));
        shelterScene(context, server, 16);
        server.runCommand("difficulty normal");
        server.runCommand("summon minecraft:creeper " + (SHELTER_CENTER.getX() - 2) + ".5 " + Y + " " + SHELTER_CENTER.getZ()
            + ".5 {NoAI:1b,PersistenceRequired:1b,ignited:1b,Fuse:600s}");
        waitForKind(context, "creeper");
        JsonObject until = new JsonObject();
        until.addProperty("within_s", 10);
        until.addProperty("max_damage", 0);
        JsonObject sealParams = new JsonObject();
        sealParams.add("until", until);
        JsonObject beside = body.command("shelterInPlace", sealParams, 400);
        server.runCommand("kill @e[type=minecraft:creeper]");
        // The seal is done when its walls stand; who still reaches the Body is said, and the caller's condition judged.
        check("completed".equals(beside.get("status").getAsString()) && "shelter_sealed".equals(beside.get("reason").getAsString())
            && beside.has("still_reached_by") && beside.get("still_reached_by").getAsString().contains("creeper blast")
            && beside.has("until_met") && !beside.get("until_met").getAsBoolean(),
            "sealed beside a swelling creeper, the seal says the creeper still reaches the Body and the condition is not met: "
                + beside.get("status") + " " + beside.get("reason") + " " + beside.get("still_reached_by") + " until "
                + beside.get("until") + " " + beside.get("until_met"));
        check(!sealed.has("still_reached_by"), "sealed from a zombie, no one still reaches the Body: " + sealed.get("still_reached_by"));
        return "zombie: " + claim.get("holds") + "; swelling creeper: " + beside.get("still_reached_by") + ", until " + beside.get("until");
    }

/**
     * A pillar three high gets the Body out of a zombie's reach but not out
     * of a skeleton's sight: it ends saying who still reaches the Body.
     */
    private static String exposurePillarStillShot(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        standAt(context, server, new BlockPos(X + 3, Y, Z + 4));
        server.runCommand("give @p minecraft:cobblestone 3");
        context.waitFor(client -> countItem(client, "cobblestone") == 3, 100);
        server.runCommand("summon minecraft:skeleton " + (X + 12) + ".5 " + Y + " " + (Z + 4)
            + ".5 {NoAI:1b,PersistenceRequired:1b,equipment:{mainhand:{id:\"minecraft:bow\",count:1}}}");
        waitForKind(context, "skeleton");
        JsonObject params = new JsonObject();
        params.addProperty("blocks", 3);
        JsonArray scaffold = new JsonArray();
        scaffold.add("cobblestone");
        params.add("scaffold_blocks", scaffold);
        JsonObject terminal = body.command("pillarUp", params, 600);
        check("completed".equals(terminal.get("status").getAsString()) && "pillar_height_reached".equals(terminal.get("reason").getAsString())
            && terminal.has("still_reached_by") && terminal.get("still_reached_by").getAsString().contains("skeleton shot")
            && !terminal.has("until_met"),
            "the pillar is done and says the skeleton still shoots the Body up there, judging nothing: " + terminal.get("status") + " "
                + terminal.get("reason") + " " + terminal.get("still_reached_by") + " until_met " + terminal.get("until_met"));
        return terminal.get("still_reached_by").getAsString();
    }

    /** The posture is the Agent's: set, said in the state, refused for a key not known, and cleared. */
    private static String exposurePostureSet(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        JsonObject posture = new JsonObject();
        posture.addProperty("safe_within_s", 5);
        posture.addProperty("safe_max_damage", 2);
        JsonObject set = body.command("setPosture", posture, 40);
        check("completed".equals(set.get("status").getAsString()) && "posture_set".equals(set.get("reason").getAsString()), "setPosture ended " + set);
        JsonObject said = body.state().getAsJsonObject("posture");
        check(said.get("safe_within_s").getAsDouble() == 5.0 && said.get("health_time_price_s").isJsonNull(),
            "the state says the posture pushed and nothing else: " + said);
        JsonObject bogus = new JsonObject();
        bogus.addProperty("safe_within_s", 7);
        bogus.addProperty("how_brave", 3);
        String refused;
        try {
            JsonObject reply = body.command("setPosture", bogus, 40);
            refused = reply.toString();
        } catch (AssertionError | RuntimeException error) {
            refused = String.valueOf(error.getMessage());
        }
        check(body.state().getAsJsonObject("posture").get("safe_within_s").getAsDouble() == 5.0,
            "a key not known refuses the whole posture: " + refused);
        JsonObject clear = new JsonObject();
        clear.add("safe_within_s", com.google.gson.JsonNull.INSTANCE);
        clear.add("safe_max_damage", com.google.gson.JsonNull.INSTANCE);
        body.command("setPosture", clear, 40);
        check(body.state().getAsJsonObject("posture").get("safe_within_s").isJsonNull(), "cleared");
        return "set " + said + "; refused " + refused.substring(0, Math.min(120, refused.length()));
    }

/**
     * At the arena's edge, with nothing under the next cell down to the
     * world's bottom: alone, the drop is one step away and timed by no one;
     * with a zombie on the inland side, its blow can push the Body over, and
     * says so. Inland, the same zombie pushes the Body over nothing.
     */
    private static String exposureDropPushed(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos edge = new BlockPos(X + 14, Y, Z + 4);
        standAt(context, server, edge);
        context.waitTicks(10);
        JsonObject alone = exposureOf(body, edge, false);
        JsonObject step = exposureSource(alone, "drop");
        check(step != null && "step".equals(step.get("via").getAsString()) && step.get("earliest_s").isJsonNull(),
            "alone at the edge, the drop is a step away and timed by no one: " + alone);
        server.runCommand("summon minecraft:zombie " + (X + 12) + ".5 " + Y + " " + (Z + 4) + ".5 {NoAI:1b,PersistenceRequired:1b}");
        waitForKind(context, "zombie");
        context.waitTicks(15);
        JsonObject pushed = exposureOf(body, edge, false);
        JsonObject melee = exposureSource(pushed, "melee"), drop = exposureSource(pushed, "drop");
        check(melee != null && melee.has("may_fall") && melee.get("may_fall").getAsBoolean()
            && melee.getAsJsonArray("fall_cell").get(0).getAsInt() > X + 14,
            "the zombie's blow can push the Body over the edge: " + melee);
        check(drop != null && "push".equals(drop.get("via").getAsString()) && earliest(drop) == earliest(melee)
            && drop.get("why").getAsString().contains("zombie"), "the drop is said at the zombie's blow: " + drop);
        JsonObject inland = exposureOf(body, new BlockPos(X + 3, Y, Z + 4), false);
        check(exposureSource(inland, "drop") == null, "inland nothing pushes the Body over a drop: " + inland);
        return "step " + step.get("why") + "; pushed " + drop.get("why") + " at " + drop.get("earliest_s") + " s over " + melee.get("fall_cell");
    }

/**
     * The strike table Baritone prices paths by: behind a wall, a zombie's
     * strike on the Body comes no later than its melee source says (sight is
     * not checked) and takes as much; far beyond its walk, nothing strikes.
     */
    private static String exposureStrikeTable(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand(fill(X + 4, Y, Z - 6, X + 4, Y + 3, Z + 9, "stone"));
        BlockPos here = new BlockPos(X + 2, Y, Z + 3);
        standAt(context, server, here);
        server.runCommand("summon minecraft:zombie " + (X + 6) + ".5 " + Y + " " + (Z + 3) + ".5 {NoAI:1b,PersistenceRequired:1b}");
        waitForKind(context, "zombie");
        context.waitTicks(10);
        JsonObject behind = exposureOf(body, here, false);
        JsonObject melee = exposureSource(behind, "melee");
        JsonObject strike = behind.getAsJsonObject("strike");
        check(strike != null && !strike.get("earliest_s").isJsonNull()
            && strike.get("earliest_s").getAsDouble() <= earliest(melee) + 0.01
            && Math.abs(strike.get("health").getAsDouble() - melee.get("health").getAsDouble()) < 0.01,
            "the strike behind the wall is no later than the melee source and takes as much: " + strike + " vs " + melee);
        JsonObject far = exposureOf(body, new BlockPos(X + 6, Y, Z + 3 + 40), false).getAsJsonObject("strike");
        check(far.get("earliest_s").isJsonNull() && far.get("health").getAsDouble() == 0.0, "far beyond its walk nothing strikes: " + far);
        JsonObject cost = body.state().getAsJsonObject("exposure_cost");
        check(cost.get("strike_cells").getAsInt() > 0, "the table has cells: " + cost);
        return "behind the wall " + strike + " (melee " + earliest(melee) + " s), cost " + cost;
    }

/**
     * An arrow already on its way at the Body is a shot source by its flight,
     * timed by when it enters the Body's box; one flying away is none.
     */
    private static String exposureArrowInFlight(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos here = new BlockPos(X + 2, Y, Z + 3);
        standAt(context, server, here);
        context.waitTicks(5);
        server.runCommand("summon minecraft:arrow " + (X + 20) + ".5 " + (Y + 1) + ".0 " + (Z + 3) + ".5 {NoGravity:1b,Motion:[-0.6d,0.0d,0.0d]}");
        context.waitTicks(3);
        JsonObject toward = exposureOf(body, here, false);
        JsonObject shot = null;
        for (com.google.gson.JsonElement element : toward.getAsJsonArray("sources")) {
            JsonObject source = element.getAsJsonObject();
            if ("flight".equals(source.get("via").getAsString())) shot = source;
        }
        check(shot != null && "shot".equals(shot.get("way").getAsString()) && earliest(shot) > 0.0 && earliest(shot) < 3.0
            && shot.get("health").getAsDouble() > 0.0, "the arrow on its way is a shot source by its flight: " + toward);
        server.runCommand("kill @e[type=minecraft:arrow]");
        server.runCommand("summon minecraft:arrow " + (X + 6) + ".5 " + (Y + 1) + ".0 " + (Z + 3) + ".5 {NoGravity:1b,Motion:[0.6d,0.0d,0.0d]}");
        context.waitTicks(3);
        JsonObject away = exposureOf(body, here, false);
        boolean none = true;
        for (com.google.gson.JsonElement element : away.getAsJsonArray("sources")) {
            if ("flight".equals(element.getAsJsonObject().get("via").getAsString())) none = false;
        }
        server.runCommand("kill @e[type=minecraft:arrow]");
        check(none, "an arrow flying away is no source: " + away);
        return "toward: " + shot;
    }

/**
     * Supposed changes, round a wall a zombie walks about:
     * the wall's two blocks before the Body taken away, the zombie comes at
     * once; three seconds gone by, it is three seconds nearer; a ring laid
     * round the Body, it strikes no more; along a path, each cell at the
     * second the Body walks into it.
     */
    private static String exposureSupposed(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand(fill(X + 4, Y, Z - 6, X + 4, Y + 3, Z + 9, "stone"));
        BlockPos here = new BlockPos(X + 2, Y, Z + 3);
        standAt(context, server, here);
        server.runCommand("summon minecraft:zombie " + (X + 6) + ".5 " + Y + " " + (Z + 3) + ".5 {NoAI:1b,PersistenceRequired:1b}");
        waitForKind(context, "zombie");
        context.waitTicks(10);
        double open = earliest(exposureSource(exposureOf(body, here, false), "melee"));
        JsonObject gap = new JsonObject();
        gap.add("pos", cellArray(here));
        JsonArray removed = new JsonArray();
        removed.add(cellArray(new BlockPos(X + 4, Y, Z + 3)));
        removed.add(cellArray(new BlockPos(X + 4, Y + 1, Z + 3)));
        gap.add("removed_blocks", removed);
        JsonObject gapData = exposureData(body, gap);
        double through = earliest(exposureSource(gapData.getAsJsonArray("cells").get(0).getAsJsonObject(), "melee"));
        check(open > 4.0 && through < 2.0, "the wall's blocks taken away, the zombie comes at once: " + open + " -> " + through + " " + gapData);
        JsonObject later = new JsonObject();
        later.add("pos", cellArray(here));
        later.addProperty("elapsed_s", 3.0);
        JsonObject laterCell = exposureData(body, later).getAsJsonArray("cells").get(0).getAsJsonObject();
        double nearer = earliest(exposureSource(laterCell, "melee"));
        check(Math.abs(nearer - (open - 3.0)) < 0.05 && laterCell.get("at_s").getAsDouble() == 3.0,
            "three seconds gone by, the zombie is three seconds nearer: " + laterCell);
        JsonObject ring = new JsonObject();
        ring.add("pos", cellArray(here));
        JsonArray added = new JsonArray();
        for (int dx = -1; dx <= 1; dx++) {
            for (int dz = -1; dz <= 1; dz++) {
                if (dx == 0 && dz == 0) continue;
                for (int dy = 0; dy <= 1; dy++) added.add(cellArray(here.offset(dx, dy, dz)));
            }
        }
        ring.add("added_blocks", added);
        JsonObject ringCell = exposureData(body, ring).getAsJsonArray("cells").get(0).getAsJsonObject();
        JsonObject ringMelee = exposureSource(ringCell, "melee");
        check(ringMelee == null || ringMelee.get("earliest_s").isJsonNull(), "a ring laid round the Body, the zombie strikes no more: " + ringCell);
        JsonObject walk = new JsonObject();
        JsonArray path = new JsonArray();
        path.add(cellArray(here));
        path.add(cellArray(here.south()));
        path.add(cellArray(here.south(2)));
        walk.add("path", path);
        JsonArray along = exposureData(body, walk).getAsJsonArray("cells");
        check(along.size() == 3 && along.get(0).getAsJsonObject().get("at_s").getAsDouble() < 0.5
            && along.get(2).getAsJsonObject().get("at_s").getAsDouble() > along.get(1).getAsJsonObject().get("at_s").getAsDouble(),
            "along a path each cell at the second the Body walks into it: " + along);
        return "open " + open + " s, wall taken away " + through + " s, 3 s later " + nearer + " s, ring " + ringMelee
            + ", path at " + along.get(2).getAsJsonObject().get("at_s");
    }

    private static JsonArray cellArray(BlockPos cell) {
        JsonArray at = new JsonArray();
        at.add(cell.getX());
        at.add(cell.getY());
        at.add(cell.getZ());
        return at;
    }

    private static JsonObject exposureData(BodyIpc body, JsonObject params) {
        JsonObject reply = body.worldRead("exposure", params);
        JsonObject data = reply.has("data") && reply.get("data").isJsonObject() ? reply.getAsJsonObject("data") : reply;
        System.out.println("[exposure supposed] " + params + " " + data);
        return data;
    }

    /** The exposure of one cell, read by world_read scope exposure. */
    private static JsonObject exposureOf(BodyIpc body, BlockPos cell, boolean sealed) {
        JsonArray at = new JsonArray();
        at.add(cell.getX());
        at.add(cell.getY());
        at.add(cell.getZ());
        JsonArray cells = new JsonArray();
        cells.add(at);
        JsonObject params = new JsonObject();
        params.add("cells", cells);
        params.addProperty("sealed", sealed);
        JsonObject reply = body.worldRead("exposure", params);
        JsonObject data = reply.has("data") && reply.get("data").isJsonObject() ? reply.getAsJsonObject("data") : reply;
        System.out.println("[exposure] " + cell.toShortString() + " " + data);
        return data.getAsJsonArray("cells").get(0).getAsJsonObject();
    }

    /** The source of this way in a cell's exposure, or null. */
    private static JsonObject exposureSource(JsonObject cell, String way) {
        for (var element : cell.getAsJsonArray("sources")) {
            JsonObject source = element.getAsJsonObject();
            if (way.equals(source.get("way").getAsString())) return source;
        }
        return null;
    }

    private static double earliest(JsonObject source) {
        return source == null || source.get("earliest_s").isJsonNull() ? Double.POSITIVE_INFINITY : source.get("earliest_s").getAsDouble();
    }

    // The cave and the tunnel of exposureCaveApart and exposureCaveOpen, forty blocks under the arena.
    private static final int CAVE_Y = Y - 40;

    /**
     * Stone forty-five blocks across round a cave forty-one long, twenty deep
     * and twelve high, full of pillars a spider climbs, and the Body's own 1x2
     * tunnel forty-one long eleven blocks of stone past the cave's side; with
     * open, a 1x2 passage joins them six blocks along. Returns the cell the
     * Body stands in, twelve blocks from the cave's edge before it.
     */
    private static BlockPos caveAndTunnel(ClientGameTestContext context, TestServerContext server, boolean open) {
        int y = CAVE_Y;
        server.runCommand(fill(X - 14, y - 1, Z - 13, X + 30, y + 13, Z + 29, "stone"));
        server.runCommand(fill(X - 12, y, Z - 11, X + 28, y + 11, Z + 8, "air"));
        for (int px = X - 10; px <= X + 26; px += 3) {
            for (int pz = Z - 9; pz <= Z + 6; pz += 3) server.runCommand(fill(px, y, pz, px, y + 11, pz, "stone"));
        }
        server.runCommand(fill(X - 12, y, Z + 20, X + 28, y + 1, Z + 20, "air"));
        if (open) server.runCommand(fill(X + 14, y, Z + 9, X + 14, y + 1, Z + 19, "air"));
        BlockPos here = new BlockPos(X + 8, y, Z + 20);
        standAt(context, server, here);
        server.runCommand("summon minecraft:cave_spider " + (X + 8) + ".5 " + y + " " + (Z + 8) + ".5 {NoAI:1b,PersistenceRequired:1b}");
        server.runCommand("summon minecraft:zombie " + (X + 5) + ".5 " + y + " " + (Z + 8) + ".5 {NoAI:1b,PersistenceRequired:1b}");
        waitForKind(context, "cave_spider");
        waitForKind(context, "zombie");
        context.waitTicks(15);
        return here;
    }

    /** Every source in this exposure that can act within its horizon. */
    private static java.util.List<String> acting(JsonObject cell) {
        java.util.List<String> found = new java.util.ArrayList<>();
        for (var element : cell.getAsJsonArray("sources")) {
            if (earliest(element.getAsJsonObject()) <= 10.0) found.add(element.toString());
        }
        return found;
    }

    /**
     * Mining in its own tunnel, the Body has a cave spider and a zombie twelve
     * blocks off in a cave of their own, with stone between and no way
     * through. The spider can climb to more cells of its cave than one walk
     * takes; nobody reaches the Body's cell for all that, in the state's
     * exposure_here and in a world read, all through a mining of two ore
     * blocks in the tunnel's wall, which ends collected.
     */
    private static String exposureCaveApart(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        try {
            BlockPos here = caveAndTunnel(context, server, false);
            JsonObject read = exposureOf(body, here, false);
            check(acting(read).isEmpty(), "with no way through, nobody reaches the Body in its tunnel: " + read);
            JsonObject cost = body.state().getAsJsonObject("exposure_cost");
            server.runCommand("give @p minecraft:iron_pickaxe");
            server.runCommand(fill(here.getX() + 1, CAVE_Y, Z + 21, here.getX() + 1, CAVE_Y + 1, Z + 21, "iron_ore"));
            JsonArray targets = new JsonArray();
            for (int dy = 0; dy <= 1; dy++) {
                JsonArray target = new JsonArray();
                target.add(here.getX() + 1); target.add(CAVE_Y + dy); target.add(Z + 21);
                targets.add(target);
            }
            JsonArray blocks = new JsonArray();
            blocks.add("iron_ore");
            JsonArray items = new JsonArray();
            items.add("raw_iron");
            JsonObject mine = new JsonObject();
            mine.add("targets", targets);
            mine.add("expected_block_ids", blocks);
            mine.add("expected_item_ids", items);
            mine.addProperty("timeout_s", 60);
            String work = body.startCommand("collectBlocks", mine, 1400);
            int samples = 0;
            JsonObject ended = null;
            for (int i = 0; i < 80 && ended == null; i++) {
                context.waitTicks(5);
                JsonObject said = body.state().getAsJsonObject("exposure_here");
                check(said != null && acting(said).isEmpty(), "while it mines, nobody reaches the Body: " + said);
                samples++;
                ended = body.terminalIfAny(work);
            }
            if (ended == null) ended = body.terminal(work, 400, () -> {});
            check("completed".equals(ended.get("status").getAsString()), "the mining ended " + ended);
            return "no source over " + samples + " samplings while mining, mining " + ended.get("status") + ", cost " + cost;
        } finally {
            server.runCommand("kill @e[type=!player]");
            server.runCommand(fill(X - 14, CAVE_Y - 1, Z - 13, X + 30, CAVE_Y + 13, Z + 29, "air"));
        }
    }

    /** The same cave with a 1x2 passage through to the tunnel: the cave spider reaches the Body by its own climb. */
    private static String exposureCaveOpen(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        try {
            BlockPos here = caveAndTunnel(context, server, true);
            JsonObject said = body.state().getAsJsonObject("exposure_here");
            JsonObject spider = null;
            for (var element : said.getAsJsonArray("sources")) {
                JsonObject source = element.getAsJsonObject();
                if ("cave_spider".equals(source.get("name").getAsString()) && "melee".equals(source.get("way").getAsString())) spider = source;
            }
            check(spider != null && earliest(spider) <= 10.0, "through the passage the cave spider reaches the Body: " + said);
            String via = spider.get("via").getAsString();
            check("climb".equals(via) || "walk".equals(via), "said by the way its walk found, not a straight line: " + spider);
            JsonObject read = exposureOf(body, here, false);
            check(!acting(read).isEmpty(), "the world read says it too: " + read);
            return "cave spider by " + via + " in " + earliest(spider) + " s, cost " + body.state().get("exposure_cost");
        } finally {
            server.runCommand("kill @e[type=!player]");
            server.runCommand(fill(X - 14, CAVE_Y - 1, Z - 13, X + 30, CAVE_Y + 13, Z + 29, "air"));
        }
    }

    /**
     * A zombie four blocks off behind a wall it cannot climb: it comes only
     * round the wall's end, so its blow is seconds later than the straight
     * line says, and on its own side of the wall at once.
     */
    private static String exposureZombieRoundWall(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand(fill(X + 4, Y, Z - 6, X + 4, Y + 3, Z + 9, "stone"));
        BlockPos here = new BlockPos(X + 2, Y, Z + 3);
        standAt(context, server, here);
        server.runCommand("summon minecraft:zombie " + (X + 6) + ".5 " + Y + " " + (Z + 3) + ".5 {NoAI:1b,PersistenceRequired:1b}");
        waitForKind(context, "zombie");
        context.waitTicks(10);
        JsonObject behind = exposureOf(body, here, false);
        JsonObject melee = exposureSource(behind, "melee");
        check(melee != null && "walk".equals(melee.get("via").getAsString()), "the zombie is said by its walk: " + behind);
        // Straight: (4 - 2) / 2.3 is under a second; round the wall's end it is over 15 steps.
        check(earliest(melee) > 4.0 && earliest(melee) <= 10.0, "the zombie reaches the Body round the wall, not through it: " + melee);
        check(melee.get("health").getAsDouble() > 0.0, "its blow says what it takes: " + melee);
        JsonObject beside = exposureSource(exposureOf(body, new BlockPos(X + 5, Y, Z + 3), false), "melee");
        check(earliest(beside) < 1.0, "on the zombie's side of the wall it strikes at once: " + beside);
        JsonObject state = body.state();
        JsonObject said = state.has("exposure_here") && state.get("exposure_here").isJsonObject() ? state.getAsJsonObject("exposure_here") : null;
        JsonObject saidMelee = said == null ? null : exposureSource(said, "melee");
        check(saidMelee != null && Math.abs(earliest(saidMelee) - earliest(melee)) < 0.5,
            "the state says the same exposure_here: " + said + " cost " + state.get("exposure_cost"));
        return "round the wall in " + earliest(melee) + " s, beside it in " + earliest(beside) + " s, cost " + state.get("exposure_cost");
    }

    /**
     * A creeper at the bottom of a pit seven deep with no way up: ten blocks
     * off in a straight line, it cannot come within its swell, so no blast
     * reaches the Body; at the pit's bottom beside it, one does.
     */
    private static String exposureCreeperInHole(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand(fill(X + 7, Y - 9, Z + 1, X + 11, Y - 1, Z + 5, "stone"));
        server.runCommand(fill(X + 8, Y - 8, Z + 2, X + 10, Y - 1, Z + 4, "air"));
        BlockPos here = new BlockPos(X + 2, Y, Z + 3);
        standAt(context, server, here);
        server.runCommand("summon minecraft:creeper " + (X + 9) + ".5 " + (Y - 8) + " " + (Z + 3) + ".5 {NoAI:1b,PersistenceRequired:1b}");
        waitForKind(context, "creeper");
        context.waitTicks(10);
        JsonObject up = exposureOf(body, here, false);
        JsonObject blast = exposureSource(up, "blast");
        check(earliest(blast) == Double.POSITIVE_INFINITY, "no blast reaches the Body from a pit with no way up: " + up);
        JsonObject rim = exposureSource(exposureOf(body, new BlockPos(X + 7, Y, Z + 3), false), "blast");
        check(earliest(rim) == Double.POSITIVE_INFINITY, "nor at the pit's rim, eight above it: " + rim);
        JsonObject down = exposureSource(exposureOf(body, new BlockPos(X + 8, Y - 8, Z + 2), false), "blast");
        check(earliest(down) <= 2.0 && down.get("health").getAsDouble() > 5.0,
            "beside it at the bottom its blast comes within the fuse and takes health: " + down);
        return "up there none; beside it " + earliest(down) + " s, " + down.get("health") + " health";
    }

    /**
     * A skeleton shut in a box of stone eight blocks off: it cannot see the
     * Body nor walk out, so no shot reaches it; with the box's near side
     * broken it shoots at once.
     */
    /**
     * A Body shut in a pocket of stone, a skeleton out in the open within its
     * range: no stand its walk reaches sees in, so it shoots nothing.
     */
    private static String exposureSealedPocket(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos here = new BlockPos(X + 3, Y, Z + 4);
        standAt(context, server, here);
        server.runCommand(fill(here.getX() - 1, Y - 1, here.getZ() - 1, here.getX() + 1, Y + 2, here.getZ() + 1, "stone"));
        server.runCommand(fill(here.getX(), Y, here.getZ(), here.getX(), Y + 1, here.getZ(), "air"));
        server.runCommand("summon minecraft:skeleton " + (X + 11) + ".5 " + Y + " " + (Z + 4)
            + ".5 {NoAI:1b,PersistenceRequired:1b,equipment:{mainhand:{id:\"minecraft:bow\",count:1}}}");
        waitForKind(context, "skeleton");
        context.waitTicks(15);
        JsonObject shut = body.state().getAsJsonObject("exposure_here");
        server.runCommand(fill(here.getX() - 1, Y, here.getZ() - 1, here.getX() + 1, Y + 2, here.getZ() + 1, "air"));
        check(earliest(exposureSource(shut, "shot")) == Double.POSITIVE_INFINITY, "shut in stone, the skeleton shoots nothing: " + shut);
        return "shut: " + shut.get("sources");
    }

    /**
     * A sitting dragon's head beside the Body: its head strikes in every
     * phase, so the Body's cell says the dragon can strike it right away.
     */
    private static String exposurePartStrikes(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 3, pz = Z + 4;
        BlockPos here = new BlockPos(px, Y, pz);
        standAt(context, server, here);
        server.runCommand("summon minecraft:ender_dragon " + (px + 9.5) + " " + (Y + 1) + " " + pz + " {NoAI:1b,Health:200.0f}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
            entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon).isEmpty(), 200);
        double hx = px + 1.5, hy = Y + 0.6, hz = pz + 0.5;
        server.computeOnServer(s -> {
            for (var d : s.overworld().getEntitiesOfClass(net.minecraft.world.entity.boss.enderdragon.EnderDragon.class,
                    new net.minecraft.world.phys.AABB(X - 16, Y - 8, Z - 16, X + 32, Y + 24, Z + 32))) {
                d.head.setPos(hx, hy, hz);
                d.getPhaseManager().setPhase(net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase.SITTING_SCANNING);
            }
            return null;
        });
        String strike = null;
        for (int tries = 0; tries < 20 && strike == null; tries++) {
            context.runOnClient(client -> {
                for (var e : client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
                        entity -> entity instanceof net.minecraft.world.entity.boss.enderdragon.EnderDragon))
                    ((net.minecraft.world.entity.boss.enderdragon.EnderDragon) e).head.setPos(hx, hy, hz);
            });
            context.waitTicks(5);
            JsonObject melee = exposureSource(body.state().getAsJsonObject("exposure_here"), "melee");
            if (melee != null && earliest(melee) == 0.0 && melee.get("health").getAsDouble() > 0.0) strike = melee.toString();
        }
        server.runCommand("kill @e[type=minecraft:ender_dragon]");
        check(strike != null, "beside its head the sitting dragon strikes nothing: " + body.state().get("exposure_here"));
        return strike;
    }

    /**
     * A skeleton on open ground behind a wall seven blocks long on each side
     * of its line to the Body: the hundreds of stands it can reach first all
     * lie behind the wall, and only stands round the wall's end see the Body.
     * It shoots from there, so the Body's cell says it can be shot, and later
     * than at once.
     */
    private static String exposureHillBeforeSight(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand(fill(X - 20, Y - 1, Z - 20, X + 28, Y - 1, Z + 28, "stone"));
        server.runCommand(fill(X + 3, Y, Z - 4, X + 3, Y + 4, Z + 10, "stone"));
        BlockPos here = new BlockPos(X - 3, Y, Z + 3);
        standAt(context, server, here);
        server.runCommand("summon minecraft:skeleton " + (X + 8) + ".5 " + Y + " " + (Z + 3)
            + ".5 {NoAI:1b,PersistenceRequired:1b,equipment:{mainhand:{id:\"minecraft:bow\",count:1}}}");
        waitForKind(context, "skeleton");
        context.waitTicks(15);
        JsonObject cell = exposureOf(body, here, false);
        JsonObject shot = exposureSource(cell, "shot");
        check(shot != null && earliest(shot) > 0.0 && earliest(shot) <= 10.0 && shot.get("health").getAsDouble() > 0.0,
            "the skeleton can come round the wall's end and shoot the Body: " + cell);
        return "shot in " + shot.get("earliest_s") + " s via " + shot.get("via") + " from " + shot.get("from_cell")
            + (shot.has("why") ? " " + shot.get("why") : "");
    }

    /**
     * The next cell of a bridge hangs over nothing and its landing, two
     * below, is a magma block that hurts whoever stands on it: the Body would
     * come down there once it steps out, and the cell says so as a place
     * that takes health, after the fall. The cell over plain floor and the
     * Body's own cell say no such place.
     */
    private static String exposureHangingLanding(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand(fill(X + 4, Y + 1, Z + 4, X + 4, Y + 1, Z + 4, "stone"));
        server.runCommand(fill(X + 5, Y - 1, Z + 4, X + 5, Y - 1, Z + 4, "magma_block"));
        BlockPos here = new BlockPos(X + 4, Y + 2, Z + 4);
        standAt(context, server, here);
        context.waitTicks(10);
        JsonObject hanging = exposureOf(body, new BlockPos(X + 5, Y + 2, Z + 4), false);
        JsonObject place = exposureSource(hanging, "place");
        check(place != null && "landing".equals(place.get("via").getAsString()) && earliest(place) > 0.0
            && place.get("health").getAsDouble() > 0.0 && place.getAsJsonArray("from_cell").get(1).getAsInt() == Y,
            "the hanging cell says where the Body lands and that it hurts there: " + hanging);
        JsonObject plain = exposureSource(exposureOf(body, new BlockPos(X + 3, Y + 2, Z + 4), false), "place");
        check(plain == null, "a hanging cell over plain floor says no place that hurts: " + plain);
        JsonObject own = exposureSource(exposureOf(body, here, false), "place");
        check(own == null, "the Body's own cell on the bridge says no place that hurts: " + own);
        return "landing " + place.get("from_cell") + " in " + place.get("earliest_s") + " s, " + place.get("health") + " a second";
    }

    private static String exposureSkeletonNoSight(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand(fill(X + 9, Y, Z + 2, X + 11, Y + 2, Z + 4, "stone"));
        server.runCommand(fill(X + 10, Y, Z + 3, X + 10, Y + 1, Z + 3, "air"));
        BlockPos here = new BlockPos(X + 2, Y, Z + 3);
        standAt(context, server, here);
        server.runCommand("summon minecraft:skeleton " + (X + 10) + ".5 " + Y + " " + (Z + 3)
            + ".5 {NoAI:1b,PersistenceRequired:1b,equipment:{mainhand:{id:\"minecraft:bow\",count:1}}}");
        waitForKind(context, "skeleton");
        context.waitTicks(10);
        JsonObject shut = exposureOf(body, here, false);
        check(earliest(exposureSource(shut, "shot")) == Double.POSITIVE_INFINITY, "a shut-in skeleton shoots nothing: " + shut);
        server.runCommand(fill(X + 9, Y, Z + 3, X + 9, Y + 1, Z + 3, "air"));
        context.waitTicks(10);
        JsonObject open = exposureOf(body, here, false);
        JsonObject shot = exposureSource(open, "shot");
        check(earliest(shot) == 0.0 && shot.get("health").getAsDouble() > 0.0, "with the box open it shoots at once: " + open);
        return "shut: none; open: " + shot.get("earliest_s") + " s, " + shot.get("health") + " a shot";
    }

    private static final String[] INSTINCT_CASES = {"instinctQuiet", "instinctDigOutGravel", "instinctLeaveFire",
        "instinctLeaveMagma", "instinctDigHotStep", "instinctLeaveCloud", "instinctLeaveLava", "instinctWaterWalk", "instinctWaterDrains",
        "instinctSurface", "instinctSurfaceUnderCeiling", "instinctSurfaceDiveFirst", "instinctSurfaceBedrock",
        "instinctSurfaceDeepWater", "instinctSurfaceAroundLedge", "instinctSurfaceUnderLid", "instinctSurfaceLeavesDigUp", "instinctWalkThroughCloud", "instinctStayWhenSet", "instinctFallingBlock", "instinctWayRoundWall", "instinctLavaSeaShore", "instinctRiseOutOfCloud",
        "instinctLavaOverHurt", "instinctLeaveWideCloud", "instinctLeaveCloudInWater", "instinctRiseAtPillarEdge", "instinctLavaDoorway", "instinctLavaCornerStep", "instinctLavaWaterfallGraze", "instinctLavaStepOnFire", "instinctPlatformInCloud", "instinctRespawnInCloud", "instinctRiseOverRaisedCloud", "instinctLeaveFireDrawingBow", "instinctLavaIntoShaft", "instinctCushionThrownUp", "instinctCushionOffPillar", "instinctStepFromSpreadingFlow", "instinctPlaceOnCraftingTable", "instinctWaitAtCloudEdge", "instinctStayLeavesBeforeDeath", "instinctWalkEndsOnPlacedBlock",
        // Last: its refused leaves rest that instinct a while.
        "instinctNoDeadlyStep",
        // After everything: it unloads a chunk on the client.
        "instinctUnloadedColumn"};

    /**
     * The Body's instincts with no command for the hazard: each case puts the
     * idle (or walking) Body in one and checks it got out by itself, alive,
     * and that the state says so. Every case prints its outcome; the group
     * fails at the end. "instinct" runs them all, the quiet one first.
     */
    private static void instinctCases(ClientGameTestContext context, TestServerContext server, BodyIpc body, String only) {
        java.util.List<String> failed = new java.util.ArrayList<>();
        for (String name : INSTINCT_CASES) {
            if (!only.equals("instinct") && !only.equals(name)) continue;
            try {
                instinctReset(context, server);
                String detail = switch (name) {
                    case "instinctQuiet" -> instinctQuiet(context, server, body);
                    case "instinctDigOutGravel" -> instinctDigOutGravel(context, server, body);
                    case "instinctLeaveFire" -> instinctLeaveBlock(context, server, body, 0, "fire");
                    case "instinctDigHotStep" -> digHotStep(context, server, body);
                    case "instinctLeaveMagma" -> instinctLeaveBlock(context, server, body, -1, "magma_block");
                    case "instinctLeaveCloud" -> instinctLeaveCloud(context, server, body);
                    case "instinctLeaveLava" -> instinctLeaveLava(context, server, body);
                    case "instinctWaterWalk" -> waterRoute(context, server, body, false);
                    case "instinctWaterDrains" -> waterRoute(context, server, body, true);
                    case "instinctSurface" -> instinctSurface(context, server, body, false);
                    case "instinctSurfaceUnderCeiling" -> instinctSurface(context, server, body, true);
                    case "instinctSurfaceDeepWater" -> instinctSurfaceDeepWater(context, server, body);
                    case "instinctSurfaceAroundLedge" -> instinctSurfaceAroundLedge(context, server, body);
                    case "instinctSurfaceDiveFirst" -> instinctSurfaceDiveFirst(context, server, body);
                    case "instinctSurfaceBedrock" -> instinctSurfaceBedrock(context, server, body);
                    case "instinctSurfaceUnderLid" -> instinctSurfaceUnderLid(context, server, body);
                    case "instinctSurfaceLeavesDigUp" -> instinctSurfaceLeavesDigUp(context, server, body);
                    case "instinctWalkThroughCloud" -> instinctWalkThroughCloud(context, server, body);
                    case "instinctStayWhenSet" -> instinctStayWhenSet(context, server, body);
                    case "instinctNoDeadlyStep" -> instinctNoDeadlyStep(context, server, body);
                    case "instinctUnloadedColumn" -> instinctUnloadedColumn(context, server, body);
                    case "instinctFallingBlock" -> instinctFallingBlock(context, server, body);
                    case "instinctWayRoundWall" -> instinctWayRoundWall(context, server, body);
                    case "instinctLavaSeaShore" -> instinctLavaSeaShore(context, server, body);
                    case "instinctRiseOutOfCloud" -> instinctRiseOutOfCloud(context, server, body);
                    case "instinctLavaOverHurt" -> instinctLavaOverHurt(context, server, body);
                    case "instinctLeaveWideCloud" -> instinctLeaveWideCloud(context, server, body);
                    case "instinctLeaveCloudInWater" -> instinctLeaveCloudInWater(context, server, body);
                    case "instinctRiseAtPillarEdge" -> instinctRiseAtPillarEdge(context, server, body);
                    case "instinctLavaDoorway" -> instinctLavaDoorway(context, server, body);
                    case "instinctLavaCornerStep" -> instinctLavaCornerStep(context, server, body);
                    case "instinctLavaWaterfallGraze" -> instinctLavaWaterfallGraze(context, server, body);
                    case "instinctLavaStepOnFire" -> instinctLavaStepOnFire(context, server, body);
                    case "instinctPlatformInCloud" -> instinctPlatformInCloud(context, server, body);
                    case "instinctRespawnInCloud" -> instinctRespawnInCloud(context, server, body);
                    case "instinctRiseOverRaisedCloud" -> instinctRiseOverRaisedCloud(context, server, body);
                    case "instinctWaitAtCloudEdge" -> instinctWaitAtCloudEdge(context, server, body);
                    case "instinctStayLeavesBeforeDeath" -> instinctStayLeavesBeforeDeath(context, server, body);
                    case "instinctWalkEndsOnPlacedBlock" -> walkEndsOnPlacedBlock(context, server, body);
                    case "instinctPlaceOnCraftingTable" -> instinctPlaceOnCraftingTable(context, server, body);
                    case "instinctStepFromSpreadingFlow" -> instinctStepFromSpreadingFlow(context, server, body);
                    case "instinctCushionThrownUp" -> instinctCushionThrownUp(context, server, body);
                    case "instinctCushionOffPillar" -> instinctCushionOffPillar(context, server, body);
                    case "instinctLavaIntoShaft" -> instinctLavaIntoShaft(context, server, body);
                    case "instinctLeaveFireDrawingBow" -> instinctLeaveFireDrawingBow(context, server, body);
                    default -> throw new AssertionError("unknown case " + name);
                };
                System.out.println("MINEBOT_INSTINCT PASS " + name + " " + detail);
            } catch (AssertionError | RuntimeException error) {
                failed.add(name);
                System.out.println("MINEBOT_INSTINCT FAIL " + name + " " + error.getMessage());
            } finally {
                server.runCommand("difficulty peaceful");
                server.runCommand("kill @e[type=!player]");
                server.runCommand(fill(SF_X - 4, Y, SF_Z - 4, SF_X + 4, Y + 12, SF_Z + 4, "air"));
                arena(server);
                server.runCommand("effect clear @p");
                server.runCommand("effect give @p minecraft:instant_health 1 10 true");
                server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
                context.waitTicks(20);
            }
        }
        check(failed.isEmpty(), "instinct cases failed: " + failed);
    }

    private static void instinctReset(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("difficulty peaceful");
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("effect clear @p");
        server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
        context.waitFor(client -> client.player.isAlive() && client.player.onGround() && client.player.getHealth() >= 20.0f
            && client.player.getAirSupply() >= client.player.getMaxAirSupply(), 400);
    }

    /** The state's last ended instinct, or null. */
    private static JsonObject lastInstinct(JsonObject state) {
        check(state.has("instinct") && state.get("instinct").isJsonObject(), "the state has no instinct fact: " + state.get("instinct"));
        JsonObject fact = state.getAsJsonObject("instinct");
        return fact.get("last").isJsonObject() ? fact.getAsJsonObject("last") : null;
    }

    /** The instincts seen while watching, in order ("active kind", then "kind outcome ticks"), and the ticks it took. */
    private record Watched(int ticks, java.util.List<String> instincts) {
        boolean saw(String entry) {
            return instincts.stream().anyMatch(seen -> seen.startsWith(entry));
        }
    }

    /**
     * Reads the state every tick until done says so or limit ticks pass
     * (ticks -1 then), keeping each instinct that ran or ended meanwhile.
     */
    private static Watched watchInstincts(ClientGameTestContext context, BodyIpc body,
                                          java.util.function.BiPredicate<JsonObject, java.util.List<String>> done, int limit) {
        long start = context.computeOnClient(client -> client.level.getGameTime());
        java.util.List<String> instincts = new java.util.ArrayList<>();
        java.util.Set<Long> ends = new java.util.HashSet<>();
        String active = null;
        while (true) {
            JsonObject state = body.state();
            JsonObject fact = state.getAsJsonObject("instinct");
            String now = fact.get("active").isJsonNull() ? null : fact.get("active").getAsString();
            if (now != null && !now.equals(active)) instincts.add("active " + now);
            active = now;
            JsonObject last = lastInstinct(state);
            if (last != null) {
                long end = state.get("game_time").getAsLong() - last.get("ago_ticks").getAsLong();
                if (end >= start && ends.add(end)) {
                    instincts.add(last.get("kind").getAsString() + " " + last.get("outcome").getAsString() + " "
                        + last.get("ticks").getAsInt());
                }
            }
            long at = context.computeOnClient(client -> client.level.getGameTime());
            if (done.test(state, instincts)) return new Watched((int) (at - start), instincts);
            if (at - start > limit) return new Watched(-1, instincts);
            context.waitTick();
        }
    }

    /** Idle for ten seconds, then an ordinary walk: no instinct moves the Body. */
    private static String instinctQuiet(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        Watched idle = watchInstincts(context, body, (state, seen) -> false, 200);
        check(idle.instincts().isEmpty(), "idle, an instinct ran: " + idle.instincts());
        JsonObject[] terminal = {null};
        String id = body.startObjective("near:" + (X + 12) + ":" + Y + ":" + (Z + 4) + ":1", 400);
        Watched walk = watchInstincts(context, body, (state, seen) -> (terminal[0] = body.terminalIfAny(id)) != null, 440);
        check(terminal[0] != null && "completed".equals(terminal[0].get("status").getAsString()), "the walk ended " + terminal[0]);
        check(walk.instincts().isEmpty(), "walking, an instinct ran: " + walk.instincts());
        return "idle 200 ticks and a walk of " + walk.ticks() + " ticks, no instinct";
    }

    /** Gravel falls down a shaft into the idle Body's head and feet: it digs itself out, as the digOut command does. */
    private static String instinctDigOutGravel(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        suffocateReset(context, server);
        suffocateWalls(server, Y, Y + 9, "stone");
        server.runCommand("item replace entity @p inventory.4 with minecraft:stone_shovel");
        context.waitFor(client -> countItem(client, "stone_shovel") == 1, 100);
        int slot = context.computeOnClient(client -> client.player.getInventory().getSelectedSlot());
        server.runCommand(fill(SF_X, Y + 3, SF_Z, SF_X, Y + 8, SF_Z, "gravel"));
        Watched dug = watchInstincts(context, body, (state, seen) -> seen.stream().anyMatch(s -> s.startsWith("dig_out "))
            && !context.computeOnClient(client -> client.player.isInWall()), 400);
        boolean alive = context.computeOnClient(client -> client.player.isAlive());
        float health = context.computeOnClient(client -> client.player.getHealth());
        check(alive && dug.saw("dig_out cleared"), "dig out by itself: alive " + alive + ", instincts " + dug.instincts());
        for (int y = Y; y <= Y + 8; y++) {
            BlockPos cell = new BlockPos(SF_X, y, SF_Z);
            check("air".equals(block(server, cell)), "the shaft at y " + y + " is " + block(server, cell));
        }
        check(context.computeOnClient(client -> client.player.getInventory().getSelectedSlot()) == slot,
            "the hand was not given back: slot " + slot + " before");
        return "health " + health + " in " + dug.ticks() + " ticks " + dug.instincts();
    }

    /**
     * Set to stay where it is put, the idle Body stands in a cloud that takes
     * six health at a hurt, through armour, seven blocks wide: it still steps out before three
     * more such hurts would take its last health, and lives. Set so, a Body
     * stood in the dragon's breath between two actions and died in seven seconds.
     */
    private static String instinctStayLeavesBeforeDeath(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos cell = new BlockPos(X + 3, Y, Z + 4);
        try {
            server.runCommand("clear @p");
            server.runCommand("tp @p " + cell.getX() + ".5 " + Y + " " + cell.getZ() + ".5 -90 0");
            server.runCommand("effect give @p minecraft:instant_health 1 10 true");
            context.waitFor(client -> client.player.onGround() && client.player.getHealth() >= 20.0f, 200);
            body.command("setInstincts", leaveHurting(false), 40);
            server.runCommand("summon minecraft:area_effect_cloud " + cell.getX() + ".5 " + Y + " " + cell.getZ() + ".5"
                + " {Radius:7.0f,Duration:600,WaitTime:0,ReapplicationDelay:20,RadiusOnUse:0f,RadiusPerTick:0f,"
                + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:1b,duration:1}]}}");
            float[] least = {20.0f};
            Watched out = watchInstincts(context, body, (state, seen) -> {
                least[0] = Math.min(least[0], context.computeOnClient(client -> client.player.getHealth()));
                return seen.stream().anyMatch(s -> s.startsWith("leave_hurt ")) && state.get("hurting_place").isJsonNull();
            }, 160);
            JsonObject state = body.state();
            float health = context.computeOnClient(client -> client.player.getHealth());
            // A death sets the Body back to leaving by itself: still set to stay, it never died.
            check(!state.get("leave_hurting_places").getAsBoolean(), "the setting went back to leave: the Body died");
            check(out.ticks() >= 0 && out.saw("leave_hurt cleared") && health > 0.0f,
                "set to stay, it stayed in the cloud: health " + health + ", least " + least[0] + ", instincts " + out.instincts());
            return "out with health " + health + ", least " + least[0] + " in " + out.ticks() + " ticks " + out.instincts();
        } finally {
            body.command("setInstincts", leaveHurting(true), 40);
            server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
            server.runCommand("effect give @p minecraft:instant_health 1 10 true");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
        }
    }

    /**
     * A walk to a cell over a lava pit, bridged block by block: it ends with
     * the Body on the last placed block, never over the cell still being
     * placed. Ended on the rim of that cell, a Body slid off into the lava.
     */
    private static String walkEndsOnPlacedBlock(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int z = Z + 4, gx = X + 7;
        try {
            server.runCommand("clear @p");
            server.runCommand("give @p minecraft:cobblestone 64");
            server.runCommand(fill(X + 2, Y - 6, z - 2, X + 10, Y - 1, z + 2, "air"));
            server.runCommand(fill(X + 2, Y - 6, z - 2, X + 10, Y - 6, z + 2, "lava"));
            server.runCommand("tp @p " + X + ".5 " + Y + " " + z + ".5 -90 0");
            context.waitFor(client -> client.player.onGround() && client.player.getBlockX() == X, 200);
            JsonObject end = body.awaitCommand(body.startObjective("xz:" + gx + ":" + z, 600), 700);
            context.waitTicks(20);
            boolean inLava = context.computeOnClient(client -> client.player.isInLava());
            float health = context.computeOnClient(client -> client.player.getHealth());
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            boolean firm = context.computeOnClient(client -> client.level.getBlockState(at.below()).isFaceSturdy(client.level, at.below(), net.minecraft.core.Direction.UP));
            check("completed".equals(end.get("status").getAsString()) && !inLava && health >= 20.0f && firm && at.getY() == Y,
                "the walk ended " + end.get("status") + "/" + end.get("reason") + " at " + at + ", in lava " + inLava + ", health " + health + ", firm " + firm);
            return "ended at " + at + " on a placed block, health " + health;
        } finally {
            server.runCommand("effect give @p minecraft:fire_resistance 30 0 true");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            server.runCommand(fill(X + 2, Y - 6, z - 2, X + 10, Y - 1, z + 2, "air"));
            server.runCommand("clear @p");
            arena(server);
        }
    }

    private static JsonObject leaveHurting(boolean on) {
        JsonObject params = new JsonObject();
        params.addProperty("leave_hurting_places", on);
        return params;
    }

    /**
     * The Agent's setting to stay: on a magma block the Body stays put for
     * three seconds; the setting given back, it steps off within a second.
     */
    private static String instinctStayWhenSet(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos cell = new BlockPos(X + 3, Y - 1, Z + 4);
        body.command("setInstincts", leaveHurting(false), 40);
        try {
            check(!body.state().get("leave_hurting_places").getAsBoolean(), "the state does not show the setting");
            server.runCommand("setblock " + cell.getX() + " " + cell.getY() + " " + cell.getZ() + " minecraft:magma_block");
            context.waitFor(client -> client.level.getBlockState(cell).is(net.minecraft.world.level.block.Blocks.MAGMA_BLOCK), 100);
            Watched stayed = watchInstincts(context, body, (state, seen) -> false, 60);
            JsonObject place = body.state().getAsJsonObject("hurting_place");
            check(place != null && place.has("health_a_second") && place.get("health_a_second").getAsFloat() == 2.0f,
                "the place's toll is not said: " + place);
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            check(stayed.instincts().isEmpty() && at.getX() == cell.getX() && at.getZ() == cell.getZ(),
                "set to stay, it moved: at " + at + ", instincts " + stayed.instincts());
            body.command("setInstincts", leaveHurting(true), 40);
            Watched out = watchInstincts(context, body, (state, seen) -> state.get("hurting_place").isJsonNull()
                && seen.stream().anyMatch(s -> s.startsWith("leave_hurt ")), 40);
            check(out.ticks() >= 0 && out.saw("leave_hurt cleared"), "set to leave again, it stayed: " + out.instincts());
            return "stayed 60 ticks, then out in " + out.ticks() + " ticks";
        } finally {
            body.command("setInstincts", leaveHurting(true), 40);
            server.runCommand("setblock " + cell.getX() + " " + cell.getY() + " " + cell.getZ() + " minecraft:stone");
        }
    }

    /**
     * A pointed dripstone falls from 14 blocks over the idle Body, as one does
     * when a cave's ceiling is dug into: it steps out from under it and takes
     * no health.
     */
    private static String instinctFallingBlock(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty normal");
        server.runCommand("summon minecraft:falling_block " + (X + 3) + ".5 " + (Y + 14) + " " + (Z + 4)
            + ".5 {BlockState:{Name:\"minecraft:pointed_dripstone\",Properties:{thickness:\"tip\",vertical_direction:\"down\"}},Time:1,HurtEntities:1b,FallHurtAmount:6.0f,FallHurtMax:40}");
        float[] least = {20.0f};
        boolean[] died = {false};
        Watched out = watchInstincts(context, body, (state, seen) -> {
            least[0] = Math.min(least[0], context.computeOnClient(client -> client.player.getHealth()));
            died[0] |= !context.computeOnClient(client -> client.player.isAlive());
            return seen.stream().anyMatch(s -> s.startsWith("leave_hurt ")) && context.computeOnClient(client -> client.level
                .getEntitiesOfClass(net.minecraft.world.entity.item.FallingBlockEntity.class, client.player.getBoundingBox().inflate(30.0)).isEmpty());
        }, 80);
        float health = least[0];
        boolean alive = !died[0];
        server.runCommand("kill @e[type=minecraft:item]");
        server.runCommand(fill(X - 2, Y, Z - 2, X + 8, Y + 15, Z + 10, "air"));
        check(alive && health >= 20.0f && out.saw("leave_hurt cleared"),
            "out from under the falling block: alive " + alive + ", health " + health + ", instincts " + out.instincts());
        return "out in " + out.ticks() + " ticks, health " + health + " " + out.instincts();
    }

    /**
     * A harming cloud lies on the top of a lone pillar six blocks up, with no
     * ground in walking reach: the Body puts a block under its feet and
     * stands one block up, out of the cloud.
     */
    private static String instinctRiseOutOfCloud(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = Z + 10, top = Y + 6;
        try {
            server.runCommand("clear @p");
            server.runCommand("give @p minecraft:cobblestone 16");
            server.runCommand(fill(cx, Y, cz, cx, top - 1, cz, "stone"));
            server.runCommand("tp @p " + cx + ".5 " + top + " " + cz + ".5 -90 0");
            context.waitFor(client -> client.player.onGround() && client.player.getBlockY() == top, 100);
            server.runCommand("summon minecraft:area_effect_cloud " + cx + ".5 " + top + " " + cz
                + ".5 {Radius:2.0f,Duration:1200,WaitTime:0,ReapplicationDelay:20,"
                + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
            Watched out = watchInstincts(context, body, (state, seen) -> seen.stream().anyMatch(s -> s.startsWith("leave_hurt "))
                && state.get("hurting_place").isJsonNull(), 80);
            boolean alive = context.computeOnClient(client -> client.player.isAlive());
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            check(alive && out.saw("leave_hurt cleared") && at.getY() == top + 1 && at.getX() == cx && at.getZ() == cz,
                "one block up out of the cloud: alive " + alive + ", at " + at + ", instincts " + out.instincts());
            return "risen to " + at + " in " + out.ticks() + " ticks " + out.instincts();
        } finally {
            server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            server.runCommand(fill(cx, Y, cz, cx, top + 2, cz, "air"));
            server.runCommand("clear @p");
            arena(server);
        }
    }

    /**
     * The cloud on a lone pillar's top while the Body stands overhanging its
     * edge: it rises over the pillar itself and never off it. The cloud waits
     * a second before it hurts: a hurt at the edge pushes a player off (each
     * one pushes away from the cloud's middle), so the rise has to come first.
     * A Body so placed put its block out over the drop and fell twenty-five
     * blocks to its death.
     */
    private static String instinctRiseAtPillarEdge(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = Z + 10, top = Y + 6;
        try {
            server.runCommand("clear @p");
            server.runCommand("give @p minecraft:cobblestone 16");
            server.runCommand(fill(cx, Y, cz, cx, top - 1, cz, "stone"));
            server.runCommand("tp @p " + (cx + 1.15) + " " + top + " " + cz + ".5 -90 0");
            context.waitFor(client -> client.player.onGround() && client.player.getY() >= top - 0.01, 100);
            server.runCommand("summon minecraft:area_effect_cloud " + cx + ".5 " + top + " " + cz
                + ".5 {Radius:2.5f,Duration:1200,WaitTime:20,ReapplicationDelay:20,"
                + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
            double[] lowest = {top};
            Watched out = watchInstincts(context, body, (state, seen) -> {
                lowest[0] = Math.min(lowest[0], context.computeOnClient(client -> client.player.getY()));
                return seen.stream().anyMatch(s -> s.startsWith("leave_hurt ")) && state.get("hurting_place").isJsonNull();
            }, 120);
            boolean alive = context.computeOnClient(client -> client.player.isAlive());
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            check(alive && lowest[0] > top - 0.5 && at.getX() == cx && at.getZ() == cz && at.getY() == top + 1,
                "risen over the pillar, never off it: alive " + alive + ", lowest " + String.format("%.2f", lowest[0])
                    + ", at " + at + ", instincts " + out.instincts());
            return "risen to " + at + " in " + out.ticks() + " ticks " + out.instincts();
        } finally {
            server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            server.runCommand(fill(cx - 2, Y, cz - 2, cx + 2, top + 2, cz + 2, "air"));
            server.runCommand("clear @p");
            arena(server);
        }
    }

    // A two-high alcove with one open side, then a turn and a dry step.
    private static String instinctLavaDoorway(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        try {
            server.runCommand("effect give @p minecraft:fire_resistance 60 0 true");
            server.runCommand(fill(X, Y, Z, X + 5, Y + 2, Z + 3, "stone"));
            server.runCommand(fill(X + 1, Y + 1, Z + 1, X + 3, Y + 2, Z + 1, "air"));
            server.runCommand(fill(X + 3, Y + 1, Z + 2, X + 3, Y + 1, Z + 2, "air"));
            server.runCommand(fill(X + 3, Y, Z + 1, X + 3, Y, Z + 2, "lava"));
            server.runCommand("tp @p " + (X + 3) + ".3 " + Y + " " + (Z + 2) + ".4");
            context.waitFor(client -> client.player.isInLava(), 200);
            Watched out = watchInstincts(context, body, (state, seen) ->
                seen.stream().anyMatch(s -> s.startsWith("leave_lava "))
                && !context.computeOnClient(client -> client.player.isInLava()), 100);
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            check(out.ticks() >= 0 && at.getX() < X + 3 && at.getY() == Y + 1,
                "exit through open side and turn onto dry bank: " + at + " " + out.instincts());
            return "on bank after " + out.ticks() + " ticks " + out.instincts();
        } finally {
            server.runCommand("effect clear @p");
            arena(server);
        }
    }

    /**
     * Thrown far into a lava sea, as a blast throws a player off an island:
     * the shore four and a half blocks off at the nearest. The Body swims to
     * it by itself (fire resistance keeps it alive long enough to judge the
     * swim, not the burning).
     */
    /**
     * Knocked into lava a block deep, the only dry step a block up and
     * diagonal to the Body, as a blast throws a player off a lava sea's shore
     * onto its corner: it climbs out in one go, not by bobbing against the
     * block's edge until the instinct runs out (a Body so placed spent seven
     * seconds in the lava).
     */
    private static String instinctLavaCornerStep(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        try {
            server.runCommand("effect give @p minecraft:fire_resistance 60 0 true");
            server.runCommand(fill(X - 1, Y, Z - 1, X + 7, Y + 1, Z + 7, "stone"));
            server.runCommand(fill(X, Y, Z, X + 6, Y + 1, Z + 6, "air"));
            server.runCommand(fill(X, Y - 1, Z, X + 6, Y - 1, Z + 6, "lava"));
            server.runCommand(fill(X + 4, Y - 1, Z + 4, X + 4, Y - 1, Z + 4, "stone"));
            server.runCommand("tp @p " + (X + 3) + ".5 " + (Y - 1) + " " + (Z + 3) + ".5");
            context.waitFor(client -> client.player.isInLava(), 200);
            Watched out = watchInstincts(context, body, (state, seen) -> seen.stream().anyMatch(s -> s.startsWith("leave_lava "))
                && !context.computeOnClient(client -> client.player.isInLava()), 300);
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            boolean once = out.instincts().stream().noneMatch(s -> s.startsWith("leave_lava timed_out"));
            check(out.ticks() >= 0 && out.ticks() <= 50 && once && at.equals(new BlockPos(X + 4, Y, Z + 4)),
                "on the step in one go: at " + at + " in " + out.ticks() + " ticks, instincts " + out.instincts());
            return "on the step at " + at + " in " + out.ticks() + " ticks " + out.instincts();
        } finally {
            server.runCommand("effect clear @p");
            arena(server);
        }
    }

    /**
     * Grazing the corner of a 1x1 falling lava column while standing on a flat
     * dry floor: leave_lava steps directly away onto a lava-free dry cell
     * without ping-ponging across the cell boundary or swimming upward into the
     * falling column.
     */
    private static String instinctLavaWaterfallGraze(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int lx = X + 2, lz = Z + 2;
        try {
            server.runCommand("effect give @p minecraft:fire_resistance 60 0 true");
            server.runCommand(fill(X - 1, Y - 2, Z - 1, X + 7, Y - 1, Z + 7, "stone"));
            server.runCommand(fill(X - 1, Y, Z - 1, X + 7, Y + 6, Z + 7, "air"));
            // 1x1 drain under the column so the falling stream stays 1x1 on the flat floor.
            server.runCommand(fill(lx, Y - 1, lz, lx, Y - 1, lz, "air"));
            // Collar around the overhead source so lava falls straight down into (lx, Y..Y+4, lz).
            server.runCommand(fill(lx - 1, Y + 5, lz - 1, lx + 1, Y + 5, lz + 1, "stone"));
            server.runCommand(fill(lx, Y + 5, lz, lx, Y + 5, lz, "lava"));
            context.waitFor(client -> !client.level.getFluidState(new BlockPos(lx, Y, lz)).isEmpty(), 300);
            // Center sits in dry cell (lx + 1, Y, lz + 1), northwest hitbox corner grazes the lava column.
            server.runCommand("tp @p " + (lx + 1) + ".05 " + Y + " " + (lz + 1) + ".15");
            context.waitFor(client -> client.player.isInLava(), 100);
            double[] maxY = {Y};
            Watched out = watchInstincts(context, body, (state, seen) -> {
                double py = context.computeOnClient(client -> client.player.getY());
                if (py > maxY[0]) maxY[0] = py;
                return seen.stream().anyMatch(s -> s.startsWith("leave_lava "))
                    && !context.computeOnClient(client -> client.player.isInLava());
            }, 200);
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            boolean timedOut = out.instincts().stream().anyMatch(s -> s.startsWith("leave_lava timed_out"));
            check(out.ticks() >= 0 && out.ticks() <= 45 && !timedOut && maxY[0] <= Y + 1.0,
                "clean escape from lava column graze: at " + at + " maxY=" + maxY[0]
                    + " in " + out.ticks() + " ticks, instincts " + out.instincts());
            return "out at " + at + String.format(java.util.Locale.ROOT, " maxY=%.2f", maxY[0])
                + " in " + out.ticks() + " ticks " + out.instincts();
        } finally {
            server.runCommand("effect clear @p");
            server.runCommand(fill(lx - 1, Y - 1, lz - 1, lx + 1, Y + 6, lz + 1, "air"));
            arena(server);
        }
    }

    /**
     * Blown off an island into a lava sea a block deep: the nearest dry
     * block, one put out from the island's corner, and the island behind it
     * burn with the blast's fire. The Body climbs out over the burning blocks
     * at once, as a player takes a second of fire over seconds of lava (a
     * Body so placed spent seven seconds in the lava and died of it).
     */
    private static String instinctLavaStepOnFire(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        try {
            server.runCommand("effect give @p minecraft:fire_resistance 60 0 true");
            server.runCommand(fill(X - 5, Y - 1, Z - 5, X + 13, Y - 1, Z + 11, "lava"));
            server.runCommand(fill(X + 4, Y - 1, Z + 4, X + 6, Y - 1, Z + 6, "netherrack"));
            server.runCommand(fill(X + 4, Y - 1, Z + 3, X + 4, Y - 1, Z + 3, "netherrack"));
            server.runCommand(fill(X + 4, Y, Z + 3, X + 6, Y, Z + 6, "fire"));
            server.runCommand(fill(X + 5, Y, Z + 3, X + 6, Y, Z + 3, "air"));
            server.runCommand("tp @p " + (X + 3) + ".2 " + (Y - 1) + " " + Z + ".4");
            context.waitFor(client -> client.player.isInLava(), 200);
            Watched out = watchInstincts(context, body, (state, seen) -> seen.stream().anyMatch(s -> s.startsWith("leave_lava "))
                && !context.computeOnClient(client -> client.player.isInLava()), 300);
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            boolean once = out.instincts().stream().noneMatch(s -> s.startsWith("leave_lava timed_out"));
            check(out.ticks() >= 0 && out.ticks() <= 90 && once && at.getZ() >= Z + 2,
                "out over the burning step in one go: at " + at + " in " + out.ticks() + " ticks, instincts " + out.instincts());
            return "out at " + at + " in " + out.ticks() + " ticks " + out.instincts();
        } finally {
            server.runCommand("effect clear @p");
            server.runCommand(fill(X + 3, Y, Z + 2, X + 7, Y, Z + 7, "air"));
            arena(server);
        }
    }

    /**
     * A growing breath cloud over the whole of a small raised platform, as on
     * the End's spawn platform after a death: no ground out of it on foot, so
     * the Body puts a block under its feet and stands over the cloud, and is
     * not pushed off the edge by its blows.
     */
    private static String instinctPlatformInCloud(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 4, cz = Z + 6, top = Y + 8;
        try {
            server.runCommand("clear @p");
            server.runCommand("give @p minecraft:cobblestone 64");
            // More health, so the case judges where the Body goes, not how long it lasts.
            server.runCommand("effect give @p minecraft:health_boost 30 4 true");
            server.runCommand("effect give @p minecraft:instant_health 1 5 true");
            server.runCommand(fill(cx - 2, top - 1, cz - 2, cx + 2, top - 1, cz + 2, "obsidian"));
            server.runCommand("tp @p " + (cx + 1.87) + " " + top + " " + cz + ".5 -90 0");
            context.waitFor(client -> client.player.onGround() && client.player.getY() >= top - 0.01, 100);
            server.runCommand("summon minecraft:area_effect_cloud " + cx + ".5 " + top + " " + cz
                + ".5 {Radius:3.0f,RadiusPerTick:0.0067f,Duration:600,WaitTime:0,ReapplicationDelay:20,"
                + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
            double[] lowest = {top};
            Watched out = watchInstincts(context, body, (state, seen) -> {
                lowest[0] = Math.min(lowest[0], context.computeOnClient(client -> client.player.getY()));
                return false;
            }, 100);
            boolean alive = context.computeOnClient(client -> client.player.isAlive());
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            boolean standing = context.computeOnClient(client -> client.player.onGround());
            check(alive && standing && lowest[0] > top - 0.5 && at.getY() >= top + 1,
                "over the cloud on the platform: alive " + alive + ", lowest " + String.format("%.2f", lowest[0])
                    + ", at " + at + ", instincts " + out.instincts());
            return "over the cloud at " + at + " in " + out.ticks() + " ticks " + out.instincts();
        } finally {
            server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
            server.runCommand("effect clear @p");
            server.runCommand("effect give @p minecraft:instant_health 1 5 true");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            server.runCommand(fill(cx - 3, top - 1, cz - 3, cx + 3, top + 3, cz + 3, "air"));
            server.runCommand("clear @p");
            arena(server);
        }
    }

    /**
     * Respawned onto a small raised platform that a breath cloud covers, as
     * the End's spawn platform after a death in the fight: the instincts are
     * the new life's as much as the old one's, and the Body rises over the
     * cloud. A Body so respawned stood in the cloud till its blows put it
     * into the void, life after life.
     */
    private static String instinctRespawnInCloud(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 4, cz = Z + 6, top = Y + 8;
        try {
            server.runCommand("gamerule keep_inventory true");
            server.runCommand("gamerule keepInventory true");
            server.runCommand("clear @p");
            server.runCommand("give @p minecraft:cobblestone 64");
            server.runCommand(fill(cx - 2, top - 1, cz - 2, cx + 2, top - 1, cz + 2, "obsidian"));
            server.runCommand("spawnpoint @p " + cx + " " + top + " " + cz);
            server.runCommand("summon minecraft:area_effect_cloud " + cx + ".5 " + top + " " + (cz - 1)
                + ".5 {Radius:3.5f,RadiusPerTick:0.0067f,Duration:900,WaitTime:0,ReapplicationDelay:20,"
                + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
            server.runCommand("kill @p");
            context.waitFor(client -> client.player != null && client.player.isAlive() && client.player.getY() >= top - 0.01
                && client.player.getY() < top + 0.5 && Math.abs(client.player.getX() - cx - 0.5) < 3, 200);
            server.runCommand("effect give @p minecraft:health_boost 30 4 true");
            server.runCommand("effect give @p minecraft:instant_health 1 5 true");
            double[] lowest = {top};
            Watched out = watchInstincts(context, body, (state, seen) -> {
                lowest[0] = Math.min(lowest[0], context.computeOnClient(client -> client.player.getY()));
                return false;
            }, 100);
            boolean alive = context.computeOnClient(client -> client.player.isAlive());
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            boolean standing = context.computeOnClient(client -> client.player.onGround());
            check(alive && standing && lowest[0] > top - 0.5 && at.getY() >= top + 1,
                "over the cloud after the respawn: alive " + alive + ", lowest " + String.format("%.2f", lowest[0])
                    + ", at " + at + ", instincts " + out.instincts());
            return "over the cloud at " + at + " " + out.instincts();
        } finally {
            server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
            server.runCommand("effect clear @p");
            server.runCommand("effect give @p minecraft:instant_health 1 5 true");
            server.runCommand("spawnpoint @p " + (X + 3) + " " + Y + " " + (Z + 4));
            server.runCommand("gamerule keep_inventory false");
            server.runCommand("gamerule keepInventory false");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            server.runCommand(fill(cx - 3, top - 1, cz - 3, cx + 3, top + 3, cz + 3, "air"));
            server.runCommand("clear @p");
            arena(server);
        }
    }

    /**
     * A breath cloud lying a block above a small raised platform, on blocks
     * an earlier pillar left there, so one block up is still in it: the Body
     * rises as many blocks as it takes. A Body so placed saw one block not
     * clear it and did nothing, and the blows put it into the void.
     */
    private static String instinctRiseOverRaisedCloud(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 4, cz = Z + 6, top = Y + 8;
        try {
            server.runCommand("clear @p");
            server.runCommand("give @p minecraft:cobblestone 64");
            server.runCommand("effect give @p minecraft:health_boost 30 4 true");
            server.runCommand("effect give @p minecraft:instant_health 1 5 true");
            server.runCommand(fill(cx - 2, top - 1, cz - 2, cx + 2, top - 1, cz + 2, "obsidian"));
            server.runCommand("tp @p " + cx + ".5 " + top + " " + cz + ".5 -90 0");
            context.waitFor(client -> client.player.onGround() && client.player.getY() >= top - 0.01, 100);
            server.runCommand("summon minecraft:area_effect_cloud " + cx + ".5 " + (top + 1) + " " + (cz + 1)
                + ".5 {Radius:5.0f,Duration:1200,WaitTime:0,ReapplicationDelay:20,"
                + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
            double[] lowest = {top};
            Watched out = watchInstincts(context, body, (state, seen) -> {
                lowest[0] = Math.min(lowest[0], context.computeOnClient(client -> client.player.getY()));
                return false;
            }, 100);
            boolean alive = context.computeOnClient(client -> client.player.isAlive());
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            boolean standing = context.computeOnClient(client -> client.player.onGround());
            check(alive && standing && lowest[0] > top - 0.5 && at.getY() >= top + 2,
                "over the raised cloud: alive " + alive + ", lowest " + String.format("%.2f", lowest[0])
                    + ", at " + at + ", instincts " + out.instincts());
            return "over the cloud at " + at + " " + out.instincts();
        } finally {
            server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
            server.runCommand("effect clear @p");
            server.runCommand("effect give @p minecraft:instant_health 1 5 true");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            server.runCommand(fill(cx - 3, top - 1, cz - 3, cx + 3, top + 4, cz + 3, "air"));
            server.runCommand("clear @p");
            arena(server);
        }
    }

    /**
     * Lava runs along a tunnel into the foot of the one-block shaft the Body
     * dug down: no shore is reached in it, and the way out is a block under
     * the feet. A Body so placed jumped in the flow till it died. Stepping
     * from the flow's front is set off, so the lava reaches the Body.
     */
    private static String instinctLavaIntoShaft(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 4, cz = Z + 6;
        try {
            server.runCommand("clear @p");
            server.runCommand("give @p minecraft:cobblestone 64");
            server.runCommand("effect give @p minecraft:fire_resistance 60 0 true");
            server.runCommand(fill(cx - 2, Y, cz - 5, cx + 2, Y + 4, cz + 2, "stone"));
            server.runCommand(fill(cx, Y, cz, cx, Y + 4, cz, "air"));
            server.runCommand(fill(cx, Y, cz - 3, cx, Y, cz - 1, "air"));
            server.runCommand("tp @p " + cx + ".5 " + Y + " " + cz + ".5 180 0");
            context.waitFor(client -> client.player.onGround() && client.player.getBlockY() == Y, 100);
            body.command("setInstincts", leaveHurting(false), 40);
            server.runCommand("setblock " + cx + " " + Y + " " + (cz - 3) + " minecraft:lava");
            context.waitFor(client -> client.player.isInLava(), 300);
            Watched out = watchInstincts(context, body, (state, seen) -> !context.computeOnClient(client -> client.player.isInLava())
                && context.computeOnClient(client -> client.player.onGround()), 160);
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            boolean inLava = context.computeOnClient(client -> client.player.isInLava());
            check(out.ticks() >= 0 && !inLava && at.getY() >= Y + 1, "out of the shaft's lava: at " + at + ", in lava " + inLava
                + ", instincts " + out.instincts());
            return "risen to " + at + " in " + out.ticks() + " ticks " + out.instincts();
        } finally {
            body.command("setInstincts", leaveHurting(true), 40);
            server.runCommand("effect clear @p");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            server.runCommand(fill(cx - 2, Y, cz - 5, cx + 2, Y + 5, cz + 2, "air"));
            server.runCommand("clear @p");
            arena(server);
        }
    }

    /**
     * A blow throws the Body up from the floor, nearly thirty blocks: water
     * is poured under it before it lands, and scooped back.
     */
    private static String instinctCushionThrownUp(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        return cushionedFall(context, server, body, 0, client -> { });
    }

    /** A blow knocks the Body off a pillar twenty-four blocks high: water is poured under it before it lands. */
    private static String instinctCushionOffPillar(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        return cushionedFall(context, server, body, 24, client -> client.player.setDeltaMovement(0.6, 0.35, 0.0));
    }

    private static String cushionedFall(ClientGameTestContext context, TestServerContext server, BodyIpc body, int high,
                                        java.util.function.Consumer<net.minecraft.client.Minecraft> blow) {
        boolean[] died = {false};
        double[] highest = {0.0};
        int cx = X + 4, cz = Z + 6;
        try {
            server.runCommand("gamerule keep_inventory true");
            server.runCommand("gamerule keepInventory true");
            server.runCommand("spawnpoint @p " + (X + 3) + " " + Y + " " + (Z + 4));
            server.runCommand("clear @p");
            server.runCommand("give @p minecraft:water_bucket 1");
            server.runCommand("effect give @p minecraft:instant_health 1 5 true");
            if (high > 0) server.runCommand(fill(cx, Y, cz, cx, Y + high - 1, cz, "cobblestone"));
            server.runCommand("tp @p " + cx + ".5 " + (Y + high) + " " + cz + ".5 -90 0");
            context.waitFor(client -> client.player.onGround() && client.player.getBlockY() == Y + high, 100);
            java.util.function.Function<net.minecraft.server.MinecraftServer, Integer> deaths = s -> s.getPlayerList().getPlayers().get(0)
                .getStats().getValue(net.minecraft.stats.Stats.CUSTOM.get(net.minecraft.stats.Stats.DEATHS));
            int before = server.computeOnServer(deaths::apply);
            context.runOnClient(client -> {
                client.player.getInventory().setSelectedSlot(4);
                blow.accept(client);
            });
            // Thrown up from the floor: a second of strong levitation carries it some thirty blocks.
            if (high == 0) server.runCommand("effect give @p minecraft:levitation 1 25 true");
            context.waitTicks(5);
            context.waitFor(client -> {
                highest[0] = Math.max(highest[0], client.player.getY() - Y);
                if (!client.player.isAlive()) died[0] = true;
                return died[0] || (client.player.onGround() && client.player.getY() < Y + high + 0.5) || client.player.isInWater();
            }, 300);
            context.waitTicks(10);
            boolean alive = !died[0] && server.computeOnServer(deaths::apply) == before
                && context.computeOnClient(client -> client.player.isAlive());
            float health = context.computeOnClient(client -> client.player.getHealth());
            String hand = context.computeOnClient(client -> countItem(client, "water_bucket") + " water buckets");
            Watched out = watchInstincts(context, body, (state, seen) -> true, 1);
            check(alive && health > 2.0f && highest[0] > 20.0, "the fall cushioned: alive " + alive + ", health " + health
                + ", up to " + String.format("%.1f", highest[0]) + ", hand " + hand);
            return "cushioned from " + String.format("%.1f", highest[0]) + " up, health " + health + ", hand " + hand;
        } finally {
            context.waitFor(client -> client.player != null && client.player.isAlive(), 300);
            server.runCommand("effect give @p minecraft:instant_health 1 5 true");
            server.runCommand("gamerule keep_inventory false");
            server.runCommand("gamerule keepInventory false");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            server.runCommand(fill(cx - 4, Y, cz - 4, cx + 4, Y + high + 2, cz + 4, "air"));
            server.runCommand("kill @e[type=minecraft:item]");
            server.runCommand("clear @p");
            arena(server);
        }
    }

    /**
     * A lava source at the closed end of a corridor three blocks off: its
     * flow runs a block in a second and a half toward the Body. It steps back
     * from the flow's front and is never in it.
     */
    private static String instinctStepFromSpreadingFlow(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 4, cz = Z + 6;
        try {
            server.runCommand("effect give @p minecraft:fire_resistance 60 0 true");
            server.runCommand(fill(cx - 4, Y, cz - 1, cx + 4, Y + 2, cz + 1, "stone"));
            server.runCommand(fill(cx - 4, Y, cz, cx + 3, Y + 1, cz, "air"));
            server.runCommand("tp @p " + cx + ".5 " + Y + " " + cz + ".5 90 0");
            context.waitFor(client -> client.player.onGround() && client.player.getBlockX() == cx, 100);
            server.runCommand("setblock " + (cx + 3) + " " + Y + " " + cz + " minecraft:lava");
            boolean[] inLava = {false};
            Watched out = watchInstincts(context, body, (state, seen) -> {
                if (context.computeOnClient(client -> client.player.isInLava())) inLava[0] = true;
                return false;
            }, 200);
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            check(!inLava[0], "kept out of the flow: in it " + inLava[0] + ", at " + at + ", instincts " + out.instincts());
            return "kept out of the flow at " + at + " " + out.instincts();
        } finally {
            server.runCommand("effect clear @p");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            server.runCommand(fill(cx - 5, Y, cz - 2, cx + 5, Y + 3, cz + 2, "air"));
            arena(server);
        }
    }

    /**
     * A furnace put on top of a crafting table: placed, not the table opened.
     * A Body asked for a furnace there opened the table four times over.
     */
    private static String instinctPlaceOnCraftingTable(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 5, cz = Z + 6;
        BlockPos target = new BlockPos(cx, Y + 1, cz);
        try {
            server.runCommand("clear @p");
            server.runCommand("give @p minecraft:furnace 1");
            server.runCommand("setblock " + cx + " " + Y + " " + cz + " minecraft:crafting_table");
            server.runCommand("tp @p " + (cx - 1) + ".5 " + Y + " " + cz + ".5 -90 0");
            context.waitFor(client -> client.player.onGround() && countItem(client, "furnace") == 1, 100);
            JsonObject place = new JsonObject();
            place.add("target", xyz(target));
            place.addProperty("block_type", "furnace");
            JsonObject placed = body.command("placeBlock", place, 200);
            boolean furnace = context.computeOnClient(client -> client.level.getBlockState(target).getBlock() == net.minecraft.world.level.block.Blocks.FURNACE);
            boolean screen = context.computeOnClient(client -> client.screen != null);
            check("completed".equals(placed.get("status").getAsString()) && furnace && !screen,
                "the furnace on the table: " + placed.get("status") + " " + placed.get("reason") + ", furnace " + furnace + ", a screen open " + screen);
            return "placed on the table: " + placed.get("reason");
        } finally {
            context.runOnClient(client -> { if (client.screen != null) client.player.closeContainer(); });
            server.runCommand("setblock " + cx + " " + (Y + 1) + " " + cz + " minecraft:air");
            server.runCommand("setblock " + cx + " " + Y + " " + cz + " minecraft:air");
            server.runCommand("clear @p");
            arena(server);
        }
    }

    /**
     * A walk to a point inside a cloud that takes health: the Body waits at
     * its edge till it clears, then arrives. A walk to a point in a growing
     * breath cloud stepped back in after every step out, six blows in seven
     * seconds, and died.
     */
    private static String instinctWaitAtCloudEdge(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("tp @p " + (X - 3.5) + " " + Y + " " + (Z + 4.5) + " -90 0");
        context.waitFor(client -> client.player.onGround() && client.player.getBlockX() == X - 4, 100);
        server.runCommand("summon minecraft:area_effect_cloud " + (X + 8.5) + " " + Y + " " + (Z + 4.5)
            + " {custom_particle:{type:\"minecraft:dragon_breath\"},Radius:3.0f,Duration:160,WaitTime:0,ReapplicationDelay:20,"
            + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
        context.waitTicks(5);
        float[] least = {20.0f};
        JsonObject[] terminal = {null};
        String id = body.startObjective("near:" + (X + 8) + ":" + Y + ":" + (Z + 4) + ":1", 600);
        Watched walk = watchInstincts(context, body, (state, seen) -> {
            least[0] = Math.min(least[0], context.computeOnClient(client -> client.player.getHealth()));
            return (terminal[0] = body.terminalIfAny(id)) != null;
        }, 640);
        double x = context.computeOnClient(client -> client.player.getX());
        check(terminal[0] != null && "completed".equals(terminal[0].get("status").getAsString()) && least[0] >= 20.0f
            && !walk.saw("leave_hurt"),
            "the walk into the cloud ended " + terminal[0] + " at x " + String.format("%.1f", x) + ", least health " + least[0]
            + ", instincts " + walk.instincts());
        return "arrived at x " + String.format("%.1f", x) + " in " + walk.ticks() + " ticks, untouched, waited "
            + terminal[0].get("hurting_place_wait_s") + " " + walk.instincts();
    }

    private static String instinctLavaSeaShore(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        try {
            server.runCommand("effect give @p minecraft:fire_resistance 60 0 true");
            server.runCommand(fill(X - 1, Y - 1, Z, X + 13, Y - 1, Z + 8, "lava"));
            server.runCommand("tp @p " + (X + 6) + ".5 " + (Y - 1) + " " + (Z + 4) + ".5");
            context.waitFor(client -> client.player.isInLava(), 200);
            Watched out = watchInstincts(context, body, (state, seen) -> seen.stream().anyMatch(s -> s.startsWith("leave_lava cleared") || s.startsWith("leave_lava left_fluid"))
                && !context.computeOnClient(client -> client.player.isInLava()), 300);
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            check(out.ticks() >= 0 && !context.computeOnClient(client -> client.player.isInLava()),
                "to the shore by itself: at " + at + ", instincts " + out.instincts());
            return "on the shore at " + at + " in " + out.ticks() + " ticks " + out.instincts();
        } finally {
            server.runCommand("effect clear @p");
            arena(server);
        }
    }

    /**
     * Fire along a dead-end corridor three cells long, the Body at its closed
     * end: the nearest ground without fire lies two blocks on, behind the end
     * wall, the ground it can walk to three blocks back. It walks back through
     * the fire and out, never into the wall.
     */
    private static String instinctWayRoundWall(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int fx = X + 3, fz = Z + 4;
        try {
            // A corridor one cell wide from fx-2 to fx, closed at fx+1, roofed so it is not left by a jump.
            server.runCommand(fill(fx + 1, Y, fz - 1, fx + 1, Y + 2, fz + 1, "stone"));
            server.runCommand(fill(fx - 2, Y, fz - 1, fx, Y + 2, fz - 1, "stone"));
            server.runCommand(fill(fx - 2, Y, fz + 1, fx, Y + 2, fz + 1, "stone"));
            server.runCommand(fill(fx - 2, Y + 2, fz, fx, Y + 2, fz, "stone"));
            server.runCommand("tp @p " + fx + ".5 " + Y + " " + fz + ".5 -90 0");
            context.waitFor(client -> client.player.onGround() && client.player.getBlockX() == fx, 100);
            server.runCommand(fill(fx - 2, Y, fz, fx, Y, fz, "fire"));
            Watched out = watchInstincts(context, body, (state, seen) -> state.get("hurting_place").isJsonNull()
                && seen.stream().anyMatch(s -> s.startsWith("leave_hurt ")), 80);
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            check(out.ticks() >= 0 && out.saw("leave_hurt cleared") && at.getX() < fx - 2,
                "round the wall out of the fire: at " + at + " in " + out.ticks() + " ticks, instincts " + out.instincts());
            return "out at " + at + " in " + out.ticks() + " ticks " + out.instincts();
        } finally {
            server.runCommand(fill(fx - 2, Y, fz - 1, fx + 1, Y + 2, fz + 1, "air"));
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            arena(server);
        }
    }

    /**
     * On a magma block topping a lone pillar 24 blocks up, the only ground
     * that takes no health lies across a two-block gap: the step over the
     * deadly drop is never taken: no instinct starts, and the Body stays
     * alive on the pillar.
     */
    private static String instinctNoDeadlyStep(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = Z + 12, top = Y + 24;
        try {
            server.runCommand(fill(cx, Y, cz, cx, top - 1, cz, "stone"));
            server.runCommand("setblock " + cx + " " + top + " " + cz + " minecraft:magma_block");
            server.runCommand(fill(cx + 3, top, cz - 1, cx + 5, top, cz + 1, "stone"));
            server.runCommand("tp @p " + cx + ".5 " + (top + 1) + " " + cz + ".5 -90 0");
            context.waitFor(client -> client.player.onGround() && client.player.getBlockY() == top + 1, 100);
            Watched held = watchInstincts(context, body, (state, seen) -> false, 80);
            boolean alive = context.computeOnClient(client -> client.player.isAlive());
            BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
            check(alive && at.getX() == cx && at.getZ() == cz && at.getY() == top + 1,
                "over the drop: alive " + alive + ", at " + at + ", instincts " + held.instincts());
            check(held.instincts().isEmpty(), "no ground on foot, yet an instinct ran: " + held.instincts());
            return "stayed on the pillar " + held.instincts();
        } finally {
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            server.runCommand(fill(cx, Y, cz - 1, cx + 5, top, cz + 1, "air"));
            arena(server);
        }
    }

    /**
     * A column the client has not loaded beside the Body (its chunk dropped
     * on the client, the floor there on the server) is unknown, not a drop:
     * an idle Body with a water bucket starts no instinct beside it, the
     * exposure names no fall there, and a step asked into it is not refused
     * as a deadly drop.
     */
    private static String instinctUnloadedColumn(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int edge = 15, cz = Z + 40;
        server.runCommand(fill(edge - 3, Y - 1, cz - 1, edge + 3, Y - 1, cz + 1, "stone"));
        server.runCommand(fill(edge - 3, Y, cz - 1, edge + 3, Y + 2, cz + 1, "air"));
        server.runCommand("give @p minecraft:water_bucket 1");
        server.runCommand("tp @p " + edge + ".5 " + Y + " " + cz + ".5 -90 0");
        context.waitFor(client -> client.player.onGround() && client.player.getBlockX() == edge && client.player.getBlockZ() == cz, 100);
        context.waitTicks(10);
        net.minecraft.world.level.ChunkPos unloaded = new net.minecraft.world.level.ChunkPos((edge + 1) >> 4, cz >> 4);
        context.runOnClient(client -> client.level.getChunkSource().drop(unloaded));
        check(context.computeOnClient(client -> !client.level.getChunkSource().hasChunk((edge + 1) >> 4, cz >> 4)), "the chunk east is still loaded");
        Watched idle = watchInstincts(context, body, (state, seen) -> false, 60);
        check(idle.instincts().isEmpty(), "beside an unloaded column an instinct ran: " + idle.instincts());
        JsonObject exposure = body.state().getAsJsonObject("exposure_here");
        for (var source : exposure.getAsJsonArray("sources")) {
            check(!"drop".equals(source.getAsJsonObject().get("way").getAsString()), "the unloaded column was said as a drop: " + exposure);
        }
        JsonObject step = new JsonObject();
        JsonArray target = new JsonArray();
        target.add(edge + 1); target.add(Y); target.add(cz);
        step.add("target", target);
        JsonObject stepped = body.command("stepTo", step, 100);
        check(!"deadly_drop_on_the_way".equals(stepped.get("reason").getAsString()),
            "a step into the unloaded column was refused as a deadly drop: " + stepped);
        return "no instinct, no drop said, step ended " + stepped.get("reason");
    }

    // The second stair is dug through a hot floor. Running past the
    // first landing put the feet on the very block still waiting to be dug.
    private static String digHotStep(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int x = X + 4, y = Y + 10, z = Z + 4;
        server.runCommand("give @p minecraft:diamond_pickaxe");
        server.runCommand(fill(x - 1, y - 3, z - 6, x + 1, y + 3, z + 2, "bedrock"));
        server.runCommand(fill(x, y, z, x, y + 1, z + 1, "air"));
        server.runCommand(fill(x, y - 2, z - 5, x, y + 1, z - 2, "air"));
        BlockPos hot = new BlockPos(x, y - 2, z - 2);
        for (double offset : new double[]{.75, .5, .35}) {
            server.runCommand("tp @p " + (x + .5) + " " + y + " " + (z + offset) + " -180 0");
            context.waitFor(c -> c.player.onGround() && c.player.blockPosition().equals(new BlockPos(x, y, z)), 100);
            server.runCommand(fill(x, y - 2, z - 5, x, y, z - 3, "netherrack"));
            server.runCommand(fill(x, y - 1, z - 1, x, y + 1, z - 1, "netherrack"));
            server.runCommand("setblock " + x + " " + (y - 2) + " " + (z - 2) + " minecraft:magma_block");
            context.waitFor(c -> c.level.getBlockState(hot).is(net.minecraft.world.level.block.Blocks.MAGMA_BLOCK), 100);
            JsonObject end = body.awaitCommand(body.startNear(x, y - 2, z - 5, 0, 200), 250);
            check("completed".equals(end.get("status").getAsString())
                    && context.computeOnClient(c -> c.level.getBlockState(hot).isAir())
                    && !"leave_hurt".equals(stringOf(end.getAsJsonObject("navigation"), "last_instinct")),
                    "hot descent failed at " + offset + ": " + ended(end) + " damage=" + end.get("damage_events"));
        }
        return "dug the hot step and reached the lower corridor";
    }

    /** The idle Body stands in fire (dy 0) or on a magma block (dy -1): it steps out within a second. */
    private static String instinctLeaveBlock(ClientGameTestContext context, TestServerContext server, BodyIpc body, int dy, String block) {
        BlockPos cell = new BlockPos(X + 3, Y + dy, Z + 4);
        server.runCommand("setblock " + cell.getX() + " " + cell.getY() + " " + cell.getZ() + " minecraft:" + block);
        context.waitFor(client -> !client.level.getBlockState(cell).isAir()
            && !client.level.getBlockState(cell).is(net.minecraft.world.level.block.Blocks.STONE), 100);
        Watched out = watchInstincts(context, body, (state, seen) -> state.get("hurting_place").isJsonNull()
            && seen.stream().anyMatch(s -> s.startsWith("leave_hurt ")), 60);
        server.runCommand("setblock " + cell.getX() + " " + cell.getY() + " " + cell.getZ() + " minecraft:" + (dy < 0 ? "stone" : "air"));
        check(out.ticks() >= 0 && out.ticks() <= 30 && out.saw("leave_hurt cleared"),
            "out of the " + block + " by itself: " + out.ticks() + " ticks, instincts " + out.instincts());
        return "out in " + out.ticks() + " ticks " + out.instincts();
    }

    /**
     * Fire under a Body drawing its bow, as a blaze's fireball lights the
     * ground under an archer: it lets go of the bow and steps out at a
     * walk, not at a drawing archer's fifth of one (a Body so caught crept
     * a block and a half in three seconds of fire).
     */
    private static String instinctLeaveFireDrawingBow(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos cell = new BlockPos(X + 3, Y, Z + 4);
        try {
            server.runCommand("clear @p");
            server.runCommand("give @p minecraft:bow 1");
            server.runCommand("give @p minecraft:arrow 16");
            context.waitFor(client -> client.player.getInventory().getItem(0).is(net.minecraft.world.item.Items.BOW), 100);
            context.runOnClient(client -> {
                client.player.getInventory().setSelectedSlot(0);
                client.options.keyUse.setDown(true);
            });
            context.waitFor(client -> client.player.isUsingItem(), 100);
            server.runCommand("setblock " + cell.getX() + " " + cell.getY() + " " + cell.getZ() + " minecraft:fire");
            Watched out = watchInstincts(context, body, (state, seen) -> state.get("hurting_place").isJsonNull()
                && seen.stream().anyMatch(s -> s.startsWith("leave_hurt ")), 80);
            boolean drawing = context.computeOnClient(client -> client.player.isUsingItem());
            check(out.ticks() >= 0 && out.ticks() <= 30 && out.saw("leave_hurt cleared"),
                "out of the fire with the bow let go: " + out.ticks() + " ticks, still drawing " + drawing + ", instincts " + out.instincts());
            return "out in " + out.ticks() + " ticks " + out.instincts();
        } finally {
            context.runOnClient(client -> client.options.keyUse.setDown(false));
            server.runCommand("setblock " + cell.getX() + " " + cell.getY() + " " + cell.getZ() + " minecraft:air");
            server.runCommand("clear @p");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            arena(server);
        }
    }

    /** A harmful lingering cloud is spawned on the idle Body: it steps out and stays out. */
    private static String instinctLeaveCloud(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        double cx = X + 3.5, cz = Z + 4.5;
        server.runCommand("summon minecraft:area_effect_cloud " + cx + " " + Y + " " + cz
            + " {custom_particle:{type:\"minecraft:dragon_breath\"},Radius:2.0f,Duration:1200,WaitTime:0,ReapplicationDelay:20,"
            + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
        context.waitFor(client -> !client.level.getEntitiesOfClass(net.minecraft.world.entity.AreaEffectCloud.class,
            client.player.getBoundingBox().inflate(4)).isEmpty(), 100);
        Watched out = watchInstincts(context, body, (state, seen) -> seen.stream().anyMatch(s -> s.startsWith("leave_hurt "))
            && state.get("hurting_place").isJsonNull(), 80);
        context.waitTicks(20);
        double away = context.computeOnClient(client -> Math.hypot(client.player.getX() - cx, client.player.getZ() - cz));
        boolean alive = context.computeOnClient(client -> client.player.isAlive());
        check(alive && out.saw("leave_hurt cleared") && away > 2.3, "out of the cloud by itself: alive " + alive + ", "
            + String.format("%.2f", away) + " blocks from its centre, instincts " + out.instincts());
        return "out in " + out.ticks() + " ticks, " + String.format("%.2f", away) + " from the centre " + out.instincts();
    }

    /**
     * Leaving a hurting floor, the Body lands in a lava pit level with it: the
     * lava takes the Body from the hurt mover at once, and it gets out alive.
     * A step back into such a pit went on as leave_hurt till the Body died.
     */
    private static String instinctLavaOverHurt(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 11, pz = Z + 9;
        server.runCommand(fill(px - 2, Y - 1, pz - 2, px + 3, Y - 1, pz + 2, "magma_block"));
        server.runCommand("setblock " + px + " " + (Y - 1) + " " + pz + " minecraft:lava");
        server.runCommand("tp @p " + (px + 1) + ".5 " + Y + " " + pz + ".5");
        Watched hurt = watchInstincts(context, body, (state, seen) -> seen.contains("active leave_hurt"), 60);
        check(hurt.ticks() >= 0, "leave_hurt starts on the magma: instincts " + hurt.instincts());
        server.runCommand("tp @p " + px + ".5 " + (Y - 1) + " " + pz + ".5");
        Watched out = watchInstincts(context, body, (state, seen) -> seen.stream().anyMatch(s -> s.startsWith("leave_lava "))
            && !context.computeOnClient(client -> client.player.isInLava()), 160);
        boolean alive = context.computeOnClient(client -> client.player.isAlive());
        float health = context.computeOnClient(client -> client.player.getHealth());
        server.runCommand(fill(px - 2, Y - 1, pz - 2, px + 3, Y - 1, pz + 2, "stone"));
        check(alive && out.saw("leave_hurt yielded_to_leave_lava") && (out.saw("leave_lava left_fluid") || out.saw("leave_lava cleared")),
            "the lava takes over from the hurt: alive " + alive + ", instincts " + out.instincts());
        return "health " + health + " out in " + out.ticks() + " ticks " + out.instincts();
    }

    /**
     * A breath cloud grown to its full width on the idle Body: the dragon's
     * fireball leaves one that widens to seven blocks. It walks out of it,
     * alive; the Body stood in such a cloud and died, finding no ground out
     * within reach.
     */
    private static String instinctLeaveWideCloud(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        double cx = X + 3.5, cz = Z + 4.5;
        server.runCommand("summon minecraft:area_effect_cloud " + cx + " " + Y + " " + cz
            + " {custom_particle:{type:\"minecraft:dragon_breath\"},Radius:7.0f,Duration:1200,WaitTime:0,ReapplicationDelay:20,"
            + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
        context.waitFor(client -> !client.level.getEntitiesOfClass(net.minecraft.world.entity.AreaEffectCloud.class,
            client.player.getBoundingBox().inflate(8)).isEmpty(), 100);
        Watched out = watchInstincts(context, body, (state, seen) -> seen.stream().anyMatch(s -> s.startsWith("leave_hurt "))
            && state.get("hurting_place").isJsonNull(), 160);
        context.waitTicks(20);
        double away = context.computeOnClient(client -> Math.hypot(client.player.getX() - cx, client.player.getZ() - cz));
        boolean alive = context.computeOnClient(client -> client.player.isAlive());
        server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
        check(alive && out.saw("leave_hurt cleared") && away > 7.3, "out of the wide cloud by itself: alive " + alive + ", "
            + String.format("%.2f", away) + " blocks from its centre, instincts " + out.instincts());
        return "out in " + out.ticks() + " ticks, " + String.format("%.2f", away) + " from the centre " + out.instincts();
    }

    /**
     * A breath cloud on the idle Body standing in water at its feet, the water
     * spread wider than the cloud: it wades out. The Body found no cell to step
     * to through such water and burned to death in the cloud.
     */
    private static String instinctLeaveCloudInWater(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int bx = X + 3, bz = Z + 4;
        double cx = bx + 0.5, cz = bz + 0.5;
        server.runCommand(fill(bx - 5, Y, bz - 5, bx + 5, Y, bz + 5, "water"));
        context.waitFor(client -> client.level.getFluidState(new BlockPos(bx, Y, bz)).is(net.minecraft.tags.FluidTags.WATER), 100);
        server.runCommand("summon minecraft:area_effect_cloud " + cx + " " + Y + " " + cz
            + " {custom_particle:{type:\"minecraft:dragon_breath\"},Radius:3.0f,Duration:1200,WaitTime:0,ReapplicationDelay:20,"
            + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
        context.waitFor(client -> !client.level.getEntitiesOfClass(net.minecraft.world.entity.AreaEffectCloud.class,
            client.player.getBoundingBox().inflate(4)).isEmpty(), 100);
        Watched out = watchInstincts(context, body, (state, seen) -> seen.stream().anyMatch(s -> s.startsWith("leave_hurt "))
            && state.get("hurting_place").isJsonNull(), 120);
        context.waitTicks(20);
        double away = context.computeOnClient(client -> Math.hypot(client.player.getX() - cx, client.player.getZ() - cz));
        boolean alive = context.computeOnClient(client -> client.player.isAlive());
        server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
        server.runCommand(fill(bx - 5, Y, bz - 5, bx + 5, Y, bz + 5, "air"));
        check(alive && out.saw("leave_hurt cleared") && away > 3.3, "out of the cloud through the water: alive " + alive + ", "
            + String.format("%.2f", away) + " blocks from its centre, instincts " + out.instincts());
        return "out in " + out.ticks() + " ticks, " + String.format("%.2f", away) + " from the centre " + out.instincts();
    }

    /** Burning at a lava lip. The source is eight steps east; its stream can drain mid-walk. */
    private static String waterRoute(ClientGameTestContext context, TestServerContext server, BodyIpc body, boolean drain) {
        int x = X + 3, z = Z + 4;
        BlockPos source = new BlockPos(x + 8, Y - 1, z);
        BlockPos water = drain ? source.west() : source;
        try {
            for (int side : new int[] {-1, 1})
                server.runCommand(fill(x - 1, Y, z + side, x + 9, Y + 2, z + side, "stone"));
            server.runCommand(fill(x - 1, Y - 1, z, x - 1, Y - 1, z, "lava"));
            if (drain) server.runCommand(fill(x + 7, Y - 1, z, x + 7, Y - 1, z, "air"));
            server.runCommand(fill(x + 8, Y - 1, z, x + 8, Y - 1, z, "water"));
            context.waitFor(c -> !c.level.getFluidState(water).isEmpty(), 80);
            server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().setRemainingFireTicks(300));
            context.waitFor(c -> c.player.isOnFire(), 60);
            JsonObject state = body.state();
            JsonObject route = state.getAsJsonObject("water_route");
            check(xyz(water).equals(state.get("water_to_step_into")) && route.getAsJsonArray("cells").size() == (drain ? 7 : 8),
                "unexpected water walk: " + route);
            JsonObject step = new JsonObject();
            step.add("target", xyz(water));
            step.add("water_route", route);
            String id = body.startCommand("stepTo", step, 100);
            if (drain) {
                context.waitFor(c -> c.player.getX() >= x + 2.5, 60);
                // Close the channel, leaving the source one cell farther on.
                server.runCommand(fill(x + 7, Y - 1, z, x + 7, Y - 1, z, "stone"));
            }
            JsonObject result = body.terminal(id, 130, () -> {});
            String reason = result.get("reason").getAsString();
            JsonObject receipt = result.getAsJsonObject("escape_path");
            JsonArray moves = receipt.getAsJsonArray("moves");
            if (drain) {
                check(reason.equals("water_target_invalid") && moves.size() >= 2 && moves.size() < 7
                    && receipt.get("invalid_after").getAsInt() == moves.size()
                    && xyz(source).equals(result.get("water_to_step_into")), "stale walk: " + reason + " " + receipt);
            } else {
                check(reason.equals("entered_water") && result.get("in_water").getAsBoolean() && moves.equals(route.get("cells")),
                    "missed a step: " + reason + " " + receipt);
                context.waitFor(c -> !c.player.isOnFire() && !c.player.isInLava() && c.player.onGround(), 60);
            }
            return reason + " " + receipt;
        } finally {
            server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().clearFire());
            arena(server);
        }
    }

    /** The idle Body stands in shallow lava: it gets out onto the bank, alive. */
    private static String instinctLeaveLava(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 11, pz = Z + 9;
        server.runCommand(fill(px - 1, Y - 1, pz - 1, px + 1, Y - 1, pz + 1, "lava"));
        server.runCommand("tp @p " + px + ".5 " + (Y - 1) + " " + pz + ".5");
        context.waitFor(client -> client.player.isInLava(), 200);
        Watched out = watchInstincts(context, body, (state, seen) -> seen.stream().anyMatch(s -> s.startsWith("leave_lava "))
            && !context.computeOnClient(client -> client.player.isInLava()), 120);
        boolean alive = context.computeOnClient(client -> client.player.isAlive());
        float health = context.computeOnClient(client -> client.player.getHealth());
        check(alive && out.saw("leave_lava left_fluid") && !context.computeOnClient(client -> client.player.isInLava()),
            "out of the lava by itself: alive " + alive + ", instincts " + out.instincts());
        return "health " + health + " out in " + out.ticks() + " ticks " + out.instincts();
    }

    /**
     * The idle Body at the bottom of a pool, its air set to 99 of 300: it
     * swims up to air before the air runs out; under a ceiling, it swims
     * aside to the opening first.
     */
    private static String instinctSurface(ClientGameTestContext context, TestServerContext server, BodyIpc body, boolean ceiling) {
        int tx = ceiling ? X + 11 : X + 6, tz = Z + 9;
        if (ceiling) {
            // A one-wide tunnel two high under glass, open at its east end up to air at Y+5.
            server.runCommand(fill(tx - 2, Y, tz - 1, tx + 2, Y + 6, tz + 1, "glass"));
            server.runCommand(fill(tx - 1, Y, tz, tx + 1, Y + 1, tz, "water"));
            server.runCommand(fill(tx + 1, Y + 2, tz, tx + 1, Y + 4, tz, "water"));
            server.runCommand(fill(tx + 1, Y + 5, tz, tx + 1, Y + 6, tz, "air"));
            server.runCommand("tp @p " + (tx - 0.5) + " " + Y + " " + (tz + 0.5));
        } else {
            server.runCommand(fill(tx - 2, Y, tz - 2, tx + 2, Y + 6, tz + 2, "glass"));
            server.runCommand(fill(tx - 1, Y, tz - 1, tx + 1, Y + 6, tz + 1, "air"));
            server.runCommand(fill(tx - 1, Y, tz - 1, tx + 1, Y + 5, tz + 1, "water"));
            server.runCommand("tp @p " + tx + ".5 " + Y + " " + tz + ".5");
        }
        context.waitFor(client -> client.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER), 100);
        context.waitTicks(10);
        server.computeOnServer(s -> {
            s.getPlayerList().getPlayers().get(0).setAirSupply(99);
            return null;
        });
        context.waitFor(client -> client.player.getAirSupply() < 100, 40);
        int[] least = {300};
        Watched up = watchInstincts(context, body, (state, seen) -> {
            least[0] = Math.min(least[0], state.get("oxygen").getAsInt());
            return seen.stream().anyMatch(s -> s.startsWith("surface "));
        }, 200);
        boolean alive = context.computeOnClient(client -> client.player.isAlive());
        try {
            check(alive && up.saw("surface cleared") && least[0] > 0, "up to air by itself: alive " + alive
                + ", least air " + least[0] + ", instincts " + up.instincts());
        } finally {
            server.runCommand(fill(tx - 2, Y, tz - 2, tx + 2, Y + 6, tz + 2, "air"));
        }
        return "least air " + least[0] + " up in " + up.ticks() + " ticks " + up.instincts();
    }

    private static String instinctSurfaceDiveFirst(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int x = X + 6, z = Z + 9;
        server.runCommand(fill(x - 1, Y, z - 1, x + 3, Y + 6, z + 1, "glass"));
        try {
            server.runCommand(fill(x, Y, z, x + 2, Y + 1, z, "water"));
            server.runCommand(fill(x, Y + 2, z, x, Y + 4, z, "water"));
            server.runCommand(fill(x + 2, Y + 2, z, x + 2, Y + 4, z, "water"));
            server.runCommand(fill(x + 2, Y + 5, z, x + 2, Y + 6, z, "air"));
            server.runCommand("tp @p " + (x + .5) + " " + (Y + 3) + " " + (z + .5));
            context.waitFor(c -> c.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER), 100);
            server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().setAirSupply(99));
            boolean[] down = {false};
            Watched up = watchInstincts(context, body, (state, seen) -> {
                if (state.get("water_mobility") instanceof JsonObject water
                        && water.get("air_progress") instanceof JsonObject air && "descending".equals(air.get("state").getAsString())) down[0] = true;
                return seen.contains("active surface") && state.get("oxygen").getAsInt() == 300 && !state.get("head_in_liquid").getAsBoolean();
            }, 240);
            check(down[0] && up.ticks() >= 0 && context.computeOnClient(c -> c.player.isAlive() && c.player.getBlockX() == x + 2),
                "did not dive under the wall and refill: " + up);
            return up.toString();
        } finally {
            server.runCommand(fill(x - 1, Y, z - 1, x + 3, Y + 6, z + 1, "air"));
        }
    }

    private static String instinctSurfaceBedrock(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int x = X + 6, z = Z + 9;
        server.runCommand(fill(x - 1, Y, z - 1, x + 1, Y + 3, z + 1, "bedrock"));
        try {
            server.runCommand(fill(x, Y, z, x, Y + 2, z, "water"));
            server.runCommand("tp @p " + (x + .5) + " " + Y + " " + (z + .5));
            context.waitFor(c -> c.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER), 100);
            server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().setAirSupply(99));
            context.waitFor(c -> c.player.getAirSupply() < 100, 40);
            JsonObject water = body.state().getAsJsonObject("water_mobility");
            check(!water.has("dig_to_air") && !water.has("air_way_blocks") && "no_way_to_air".equals(
                water.getAsJsonObject("air_progress").get("state").getAsString()), "sealed: " + water);
            // No route and nothing over the head that breaks: the instinct owns the
            // Body all the same, swims up against the lid and says no route is estimated.
            JsonObject[] owned = {null};
            boolean[] jumping = {false};
            Watched held = watchInstincts(context, body, (state, seen) -> {
                JsonObject fact = state.getAsJsonObject("instinct");
                if ("surface".equals(stringOf(fact, "active")) && "none_estimated".equals(stringOf(fact, "air_route"))) owned[0] = fact;
                jumping[0] |= context.computeOnClient(c -> c.options.keyJump.isDown());
                return owned[0] != null && jumping[0];
            }, 40);
            check(owned[0] != null && !owned[0].has("dig_to_air") && jumping[0],
                "under bedrock the instinct did not own the Body rising: " + owned[0] + " jump " + jumping[0] + " " + held.instincts());
            // A changed world permits a fresh choice, without waiting for an instinct cooldown.
            server.runCommand(fill(x, Y + 3, z, x, Y + 3, z, "air"));
            Watched up = watchInstincts(context, body, (state, seen) -> seen.contains("active surface")
                && state.get("oxygen").getAsInt() == 300 && !state.get("head_in_liquid").getAsBoolean(), 160);
            check(up.ticks() >= 0 && context.computeOnClient(c -> c.player.isAlive()), "new opening: " + up);
            return up.toString();
        } finally {
            server.runCommand(fill(x - 1, Y, z - 1, x + 1, Y + 3, z + 1, "air"));
        }
    }

    private static String instinctSurfaceAroundLedge(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int x = X + 6, z = Z + 9;
        server.runCommand(fill(x - 1, Y, z - 1, x + 3, Y + 3, z + 2, "glass"));
        try {
            server.runCommand(fill(x, Y, z, x + 2, Y + 1, z + 1, "water"));
            server.runCommand(fill(x + 1, Y, z, x + 1, Y, z, "glass"));
            server.runCommand(fill(x + 2, Y + 2, z, x + 2, Y + 3, z, "air"));
            server.runCommand("tp @p " + (x + 0.5) + " " + Y + " " + (z + 0.5));
            context.waitFor(client -> client.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER), 100);
            server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().setAirSupply(99));
            Watched up = watchInstincts(context, body, (state, seen) -> seen.contains("active surface")
                && state.get("oxygen").getAsInt() == 300 && !state.get("head_in_liquid").getAsBoolean(), 220);
            check(up.ticks() >= 0 && context.computeOnClient(client -> client.player.isAlive()),
                "could not swim around the ledge to air: " + up);
            return "around the ledge in " + up.ticks() + " ticks";
        } finally {
            server.runCommand(fill(x - 1, Y, z - 1, x + 3, Y + 3, z + 2, "air"));
        }
    }

    /**
     * At the floor of water eighteen deep and twenty-five wide, air low: the
     * way up is straight up, past what a search spreading evenly through the
     * water reaches. The Body swims up by itself and breathes.
     */
    private static String instinctSurfaceDeepWater(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int tx = X + 30, tz = Z + 30, top = Y + 17;
        server.runCommand(fill(tx - 13, Y - 1, tz - 13, tx + 13, top + 2, tz + 13, "glass"));
        server.runCommand(fill(tx - 12, Y, tz - 12, tx + 12, top + 2, tz + 12, "air"));
        server.runCommand(fill(tx - 12, Y, tz - 12, tx + 12, top, tz + 12, "water"));
        try {
            server.runCommand("tp @p " + tx + ".5 " + Y + " " + tz + ".5");
            context.waitFor(client -> client.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER)
                && client.player.getY() < Y + 1.0, 100);
            context.waitTicks(10);
            server.computeOnServer(s -> {
                s.getPlayerList().getPlayers().get(0).setAirSupply(99);
                return null;
            });
            context.waitFor(client -> client.player.getAirSupply() < 100, 40);
            int[] least = {300};
            Watched up = watchInstincts(context, body, (state, seen) -> {
                least[0] = Math.min(least[0], state.get("oxygen").getAsInt());
                return seen.stream().anyMatch(s -> s.startsWith("surface ") && !s.startsWith("surface timed_out"));
            }, 400);
            boolean alive = context.computeOnClient(client -> client.player.isAlive());
            check(alive && up.saw("surface cleared") && !up.saw("surface no_way_out"),
                "up eighteen blocks to air by itself: alive " + alive + ", least air " + least[0] + ", instincts " + up.instincts());
            return "least air " + least[0] + " up in " + up.ticks() + " ticks " + up.instincts();
        } finally {
            server.runCommand(fill(tx - 13, Y - 1, tz - 13, tx + 13, top + 2, tz + 13, "air"));
        }
    }

    /**
     * Water sealed under glass with a dirt lid over the column, air low, a
     * shovel in the bag: no swim route to air is estimated, and the air
     * instinct still owns the Body. Its fact says no route is estimated and
     * what lies over the head (dig_to_air); it breaks the lid with the shovel,
     * rises and breathes by itself.
     */
    private static String instinctSurfaceUnderLid(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int tx = X + 6, tz = Z + 9;
        server.runCommand(fill(tx - 1, Y, tz - 1, tx + 1, Y + 4, tz + 1, "glass"));
        server.runCommand(fill(tx, Y, tz, tx, Y + 2, tz, "water"));
        server.runCommand(fill(tx, Y + 3, tz, tx, Y + 3, tz, "dirt"));
        server.runCommand(fill(tx, Y + 4, tz, tx, Y + 4, tz, "air"));
        server.runCommand("give @p minecraft:iron_shovel 1");
        try {
            server.runCommand("tp @p " + tx + ".5 " + Y + " " + tz + ".5");
            context.waitFor(client -> client.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER), 100);
            context.waitTicks(10);
            server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().setAirSupply(99));
            context.waitFor(client -> client.player.getAirSupply() < 100, 40);
            JsonObject[] said = {null};
            Watched up = watchInstincts(context, body, (state, seen) -> {
                JsonObject fact = state.getAsJsonObject("instinct");
                if (said[0] == null && "surface".equals(stringOf(fact, "active")) && "none_estimated".equals(stringOf(fact, "air_route"))) said[0] = fact;
                return said[0] != null && state.get("oxygen").getAsInt() == 300 && !state.get("head_in_liquid").getAsBoolean();
            }, 400);
            boolean alive = context.computeOnClient(c -> c.player.isAlive());
            check(said[0] != null && said[0].get("dig_to_air") instanceof JsonObject dig && dig.get("blocks").getAsInt() == 1
                    && dig.getAsJsonArray("air").get(1).getAsInt() == Y + 4,
                "under the lid the instinct did not own the Body saying no route: " + said[0] + ", instincts " + up.instincts());
            check(up.ticks() >= 0 && alive && up.saw("surface cleared"), "did not break the lid and breathe: alive " + alive + ", instincts " + up.instincts());
            check(server.computeOnServer(s -> !s.overworld().getBlockState(new BlockPos(tx, Y + 3, tz))
                .is(net.minecraft.world.level.block.Blocks.DIRT)), "the lid still stands: " + up.instincts());
            return "said " + said[0] + ", breathing in " + up.ticks() + " ticks " + up.instincts();
        } finally {
            server.runCommand(fill(tx - 1, Y, tz - 1, tx + 1, Y + 4, tz + 1, "air"));
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
            server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        }
    }

    /**
     * The same sealed column under a stone lid, a mineBlock already breaking
     * the lid by hand when the air runs low: the instinct leaves the Body to
     * the run digging its way up, and says so. Once the run is cancelled, the
     * instinct owns the Body, no route estimated.
     */
    private static String instinctSurfaceLeavesDigUp(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int tx = X + 6, tz = Z + 9;
        server.runCommand(fill(tx - 1, Y, tz - 1, tx + 1, Y + 4, tz + 1, "glass"));
        server.runCommand(fill(tx, Y, tz, tx, Y + 2, tz, "water"));
        server.runCommand(fill(tx, Y + 3, tz, tx, Y + 3, tz, "stone"));
        server.runCommand(fill(tx, Y + 4, tz, tx, Y + 4, tz, "air"));
        BlockPos lid = new BlockPos(tx, Y + 3, tz);
        server.runCommand("effect give @p minecraft:mining_fatigue 30 2 true");
        String id = null;
        try {
            server.runCommand("tp @p " + tx + ".5 " + Y + " " + tz + ".5");
            context.waitFor(client -> client.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER), 100);
            context.waitTicks(10);
            JsonObject mine = new JsonObject();
            mine.add("target", xyz(lid));
            mine.addProperty("block_type", "stone");
            id = body.startCommand("mineBlock", mine, 1200);
            context.waitFor(client -> client.gameMode instanceof dev.minebot.client.body.mixin.MiningProgressAccessor mining
                && mining.minebot$isDestroying() && lid.equals(mining.minebot$destroyBlockPos()), 100);
            server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().setAirSupply(99));
            context.waitFor(client -> client.player.getAirSupply() < 100, 40);
            String[] left = {null};
            String[] sampled = {""};
            Watched digging = watchInstincts(context, body, (state, seen) -> {
                JsonObject fact = state.getAsJsonObject("instinct");
                if (sampled[0].isEmpty()) sampled[0] = fact.toString();
                if (fact.has("left_to_run_digging_up")) left[0] = fact.get("left_to_run_digging_up").getAsString();
                return left[0] != null;
            }, 12);
            check(digging.instincts().isEmpty() && "mineBlock".equals(left[0]),
                "the instinct took the Body from the run digging up: left " + left[0] + ", instincts " + digging.instincts() + ", first " + sampled[0]);
            body.cancel(id);
            id = null;
            JsonObject[] owned = {null};
            Watched after = watchInstincts(context, body, (state, seen) -> {
                JsonObject fact = state.getAsJsonObject("instinct");
                if ("surface".equals(stringOf(fact, "active")) && "none_estimated".equals(stringOf(fact, "air_route"))) owned[0] = fact;
                return owned[0] != null;
            }, 60);
            check(owned[0] != null, "with the dig cancelled the instinct did not own the Body: " + after.instincts());
            return "left to mineBlock while breaking, then " + owned[0];
        } finally {
            if (id != null) body.cancel(id);
            server.runCommand("effect clear @p minecraft:mining_fatigue");
            server.runCommand(fill(tx - 1, Y, tz - 1, tx + 1, Y + 4, tz + 1, "air"));
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
            server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        }
    }

    /**
     * A walk is under way when a harmful cloud lands on the Body: it steps
     * out by itself, and the same walk goes on and arrives.
     */
    private static String instinctWalkThroughCloud(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("tp @p " + (X - 3.5) + " " + Y + " " + (Z + 4.5) + " -90 0");
        context.waitFor(client -> client.player.onGround() && client.player.getBlockX() == X - 4, 100);
        JsonObject[] terminal = {null};
        boolean[] summoned = {false};
        String id = body.startObjective("near:" + (X + 12) + ":" + Y + ":" + (Z + 4) + ":1", 600);
        Watched walk = watchInstincts(context, body, (state, seen) -> {
            if (!summoned[0] && context.computeOnClient(client -> client.player.getX() >= X - 1.0)) {
                double[] at = context.computeOnClient(client -> new double[]{client.player.getX(), client.player.getZ()});
                server.runCommand("summon minecraft:area_effect_cloud " + at[0] + " " + Y + " " + at[1]
                    + " {custom_particle:{type:\"minecraft:dragon_breath\"},Radius:2.0f,Duration:1200,WaitTime:0,ReapplicationDelay:20,"
                    + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
                summoned[0] = true;
            }
            return (terminal[0] = body.terminalIfAny(id)) != null;
        }, 640);
        boolean alive = context.computeOnClient(client -> client.player.isAlive());
        double x = context.computeOnClient(client -> client.player.getX());
        check(summoned[0] && terminal[0] != null && "completed".equals(terminal[0].get("status").getAsString()),
            "the walk ended " + terminal[0] + " at x " + String.format("%.1f", x) + ", instincts " + walk.instincts());
        check(alive && walk.saw("leave_hurt cleared"), "the cloud on the walking Body: alive " + alive + ", instincts " + walk.instincts());
        return "arrived at x " + String.format("%.1f", x) + " in " + walk.ticks() + " ticks " + walk.instincts();
    }

    private static void suffocateCases(ClientGameTestContext context, TestServerContext server, BodyIpc body, String only) {
        java.util.List<String> failed = new java.util.ArrayList<>();
        for (String name : SUFFOCATE_CASES) {
            if (!only.equals("suffocate") && !only.equals(name)) continue;
            try {
                suffocateReset(context, server);
                String detail = switch (name) {
                    case "suffocateGravelColumn" -> suffocateGravelColumn(context, server, body);
                    case "suffocateHeadInStone" -> suffocateHeadInStone(context, server, body);
                    case "suffocateSandDuringWork" -> suffocateSandDuringWork(context, server, body);
                    case "suffocateShelterOverGravel" -> suffocateShelterOverGravel(context, server, body);
                    default -> throw new AssertionError("unknown case " + name);
                };
                System.out.println("MINEBOT_SUFFOCATE PASS " + name + " " + detail);
            } catch (AssertionError | RuntimeException error) {
                failed.add(name);
                System.out.println("MINEBOT_SUFFOCATE FAIL " + name + " " + error.getMessage());
            } finally {
                server.runCommand("difficulty peaceful");
                server.runCommand("kill @e[type=!player]");
                server.runCommand(fill(SF_X - 4, Y, SF_Z - 4, SF_X + 4, Y + 12, SF_Z + 4, "air"));
                arena(server);
                server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
                server.runCommand("effect give @p minecraft:instant_health 1 10 true");
                context.waitTicks(20);
            }
        }
        check(failed.isEmpty(), "suffocation cases failed: " + failed);
    }

    /** Real harm: no peaceful healing and hunger under 18, so health only falls while a block is in the head. */
    private static void suffocateReset(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("kill @e[type=!player]");
        server.runCommand(fill(SF_X - 4, Y, SF_Z - 4, SF_X + 4, Y + 12, SF_Z + 4, "air"));
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("effect clear @p");
        server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        server.runCommand("time set day");
        server.runCommand("tp @p " + SF_X + ".5 " + Y + " " + SF_Z + ".5");
        context.waitFor(client -> client.player.isAlive() && client.player.onGround() && client.player.getHealth() >= 20.0f
            && client.player.blockPosition().equals(new BlockPos(SF_X, Y, SF_Z)), 400);
        server.runCommand("difficulty easy");
        server.computeOnServer(s -> {
            var food = s.getPlayerList().getPlayers().get(0).getFoodData();
            food.setFoodLevel(17);
            food.setSaturation(0.0f);
            return null;
        });
        context.waitFor(client -> client.player.getFoodData().getFoodLevel() == 17, 100);
    }

    /**
     * Walls around the Body's column from y1 to y2, the column itself left
     * alone. Enclosed, as in a shaft or a cave pocket: in the open the client
     * pushes a player out of a block sideways by itself.
     */
    private static void suffocateWalls(TestServerContext server, int y1, int y2, String block) {
        server.runCommand(fill(SF_X - 1, y1, SF_Z - 1, SF_X + 1, y2, SF_Z - 1, block));
        server.runCommand(fill(SF_X - 1, y1, SF_Z + 1, SF_X + 1, y2, SF_Z + 1, block));
        server.runCommand(fill(SF_X - 1, y1, SF_Z, SF_X - 1, y2, SF_Z, block));
        server.runCommand(fill(SF_X + 1, y1, SF_Z, SF_X + 1, y2, SF_Z, block));
    }

    /** The state's inside_block entry for one part of the Body (head or feet), or null. */
    private static JsonObject insidePart(JsonObject state, String part) {
        if (!state.has("inside_block") || !state.get("inside_block").isJsonArray()) return null;
        for (var value : state.getAsJsonArray("inside_block")) {
            JsonObject cell = value.getAsJsonObject();
            if (part.equals(cell.get("part").getAsString())) return cell;
        }
        return null;
    }

    private static boolean insideAt(JsonObject cell, String block, int x, int y, int z) {
        if (cell == null || !block.equals(cell.get("block").getAsString())) return false;
        JsonArray pos = cell.getAsJsonArray("pos");
        return pos.get(0).getAsInt() == x && pos.get(1).getAsInt() == y && pos.get(2).getAsInt() == z;
    }

    private static String insideTool(JsonObject cell) {
        return cell == null || !cell.has("tool") || cell.get("tool").isJsonNull() ? null : cell.get("tool").getAsString();
    }

    /**
     * Out alive, head and feet in air, and the state says so; every miss is
     * listed. When digOut did not get the Body out, the next ten seconds of
     * health are said too: what staying in the block costs.
     */
    private static String suffocateOut(ClientGameTestContext context, BodyIpc body, JsonObject out, java.util.List<String> misses) {
        String status = out.has("status") ? out.get("status").getAsString() : String.valueOf(out.get("type"));
        if (!"completed".equals(status)) misses.add("digOut ended " + status + " " + out.get("reason") + " " + out.get("message"));
        context.waitTicks(10);
        float health = context.computeOnClient(client -> client.player.getHealth());
        boolean inWall = context.computeOnClient(client -> client.player.isInWall());
        if (inWall && context.computeOnClient(client -> client.player.isAlive())) {
            for (int tick = 0; tick < 200 && context.computeOnClient(client -> client.player.isAlive()); tick++) context.waitTick();
            misses.add("left in the block: health " + health + ", ten seconds later "
                + context.computeOnClient(client -> client.player.getHealth()));
        }
        boolean alive = context.computeOnClient(client -> client.player.isAlive());
        if (!alive) misses.add("the Body died");
        else if (health <= 10) misses.add("health " + health);
        if (alive) {
            JsonObject after = body.state();
            if (!after.has("inside_block") || !after.get("inside_block").isJsonNull()) {
                misses.add("out, the state said inside_block " + after.get("inside_block"));
            }
        }
        check(misses.isEmpty(), String.join("; ", misses));
        return "health " + health + " reason " + out.get("reason") + " blocks_broken " + out.get("blocks_broken");
    }

    /** Six gravel fall down a 1x1 shaft onto the Body: one lands at its feet, one in its head, four above. */
    private static String suffocateGravelColumn(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        suffocateWalls(server, Y, Y + 9, "stone");
        // In the bag, not the hotbar: the Body takes it out to dig.
        server.runCommand("item replace entity @p inventory.4 with minecraft:stone_shovel");
        context.waitFor(client -> countItem(client, "stone_shovel") == 1, 100);
        server.runCommand(fill(SF_X, Y + 3, SF_Z, SF_X, Y + 8, SF_Z, "gravel"));
        context.waitFor(client -> client.player.isInWall() || !client.player.isAlive(), 200);
        JsonObject buried = body.state();
        java.util.List<String> misses = new java.util.ArrayList<>();
        JsonObject head = insidePart(buried, "head"), feet = insidePart(buried, "feet");
        if (!insideAt(head, "gravel", SF_X, Y + 1, SF_Z) || !insideAt(feet, "gravel", SF_X, Y, SF_Z)) {
            misses.add("head and feet in gravel, the state said inside_block " + buried.get("inside_block"));
        } else if (!"stone_shovel".equals(insideTool(head))) misses.add("the tool named for the gravel: " + head);
        String result = suffocateOut(context, body, body.command("digOut", new JsonObject(), 600), misses);
        for (int y = Y; y <= Y + 8; y++) {
            BlockPos cell = new BlockPos(SF_X, y, SF_Z);
            check("air".equals(block(server, cell)), "the shaft at y " + y + " is " + block(server, cell));
        }
        return result;
    }

    /**
     * Gravel fell into the cells the Body stands in, the shaft walls whole all
     * round: a seal there is no shelter. It was said sealed while the Body
     * suffocated; the shelter now says the Body is inside a block.
     */
    private static String suffocateShelterOverGravel(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        suffocateWalls(server, Y, Y + 9, "stone");
        server.runCommand("give @p minecraft:cobblestone 16");
        server.runCommand("item replace entity @p inventory.4 with minecraft:stone_shovel");
        context.waitFor(client -> countItem(client, "cobblestone") == 16 && countItem(client, "stone_shovel") == 1, 100);
        server.runCommand(fill(SF_X, Y + 3, SF_Z, SF_X, Y + 8, SF_Z, "gravel"));
        context.waitFor(client -> client.player.isInWall() || !client.player.isAlive(), 200);
        java.util.List<String> misses = new java.util.ArrayList<>();
        JsonObject sealed = body.command("shelterInPlace", new JsonObject(), 600);
        String status = sealed.has("status") ? sealed.get("status").getAsString() : String.valueOf(sealed.get("type"));
        String reason = sealed.has("reason") ? sealed.get("reason").getAsString() : "";
        // The Body digs itself out by instinct while the shelter waits: a seal
        // is honest only with nothing left in the Body's cells.
        JsonObject after = body.state();
        boolean inside = insidePart(after, "head") != null || insidePart(after, "feet") != null;
        if ("completed".equals(status) && inside) misses.add("the shelter said " + reason + " with the Body inside gravel");
        else if (!"completed".equals(status) && !"inside_block".equals(reason)) misses.add("the shelter ended " + status + " " + reason);
        String result = suffocateOut(context, body, body.command("digOut", new JsonObject(), 600), misses);
        return result + " shelter " + status + " " + reason;
    }

    /** Teleported into stone, head and feet: digOut breaks both with the pickaxe from the bag and stands in air. */
    private static String suffocateHeadInStone(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("item replace entity @p inventory.4 with minecraft:wooden_pickaxe");
        context.waitFor(client -> countItem(client, "wooden_pickaxe") == 1, 100);
        server.runCommand(fill(SF_X - 1, Y, SF_Z - 1, SF_X + 1, Y + 2, SF_Z + 1, "stone"));
        server.runCommand("tp @p " + SF_X + ".5 " + Y + " " + SF_Z + ".5");
        context.waitFor(client -> client.player.isInWall() || !client.player.isAlive(), 100);
        JsonObject buried = body.state();
        java.util.List<String> misses = new java.util.ArrayList<>();
        JsonObject head = insidePart(buried, "head"), feet = insidePart(buried, "feet");
        if (!insideAt(head, "stone", SF_X, Y + 1, SF_Z) || !insideAt(feet, "stone", SF_X, Y, SF_Z)) {
            misses.add("head and feet in stone, the state said inside_block " + buried.get("inside_block"));
        } else if (!"wooden_pickaxe".equals(insideTool(head))) misses.add("the tool named for the stone: " + head);
        String result = suffocateOut(context, body, body.command("digOut", new JsonObject(), 600), misses);
        for (BlockPos cell : new BlockPos[]{new BlockPos(SF_X, Y, SF_Z), new BlockPos(SF_X, Y + 1, SF_Z)}) {
            check("air".equals(block(server, cell)), "the Body's cell " + cell + " is " + block(server, cell));
        }
        boolean standing = context.computeOnClient(client -> client.player.onGround()
            && client.player.blockPosition().equals(new BlockPos(SF_X, Y, SF_Z)));
        check(standing, "the Body does not stand in its cleared cell");
        return result;
    }

    /**
     * Sand falls on the Body while it breaks the planks around its feet in a
     * shaft: the work is stopped, as protection stops it, and digOut gets the
     * Body out by hand.
     */
    private static String suffocateSandDuringWork(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        suffocateWalls(server, Y, Y + 2, "stone");
        BlockPos[] planks = {
            new BlockPos(SF_X + 1, Y, SF_Z), new BlockPos(SF_X - 1, Y, SF_Z), new BlockPos(SF_X, Y, SF_Z + 1),
            new BlockPos(SF_X, Y, SF_Z - 1)};
        JsonArray targets = new JsonArray();
        for (BlockPos at : planks) {
            server.runCommand("setblock " + at.getX() + " " + at.getY() + " " + at.getZ() + " minecraft:oak_planks");
            JsonArray target = new JsonArray();
            target.add(at.getX()); target.add(at.getY()); target.add(at.getZ());
            targets.add(target);
        }
        context.waitTicks(5);
        JsonArray ids = new JsonArray();
        ids.add("oak_planks");
        JsonObject collect = new JsonObject();
        collect.add("targets", targets);
        collect.add("expected_block_ids", ids);
        collect.add("expected_item_ids", ids);
        collect.addProperty("timeout_s", 60);
        String work = body.startCommand("collectBlocks", collect, 1400);
        context.waitTicks(30);
        JsonObject early = body.terminalIfAny(work);
        check(early == null, "the collection ended before the sand fell: " + (early == null ? "" : early.get("status") + " " + early.get("reason")));
        BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
        server.runCommand(fill(at.getX(), at.getY() + 3, at.getZ(), at.getX(), at.getY() + 5, at.getZ(), "sand"));
        context.waitFor(client -> client.player.isInWall() || !client.player.isAlive(), 200);
        JsonObject buried = body.state();
        java.util.List<String> misses = new java.util.ArrayList<>();
        JsonObject head = insidePart(buried, "head");
        if (!insideAt(head, "sand", at.getX(), at.getY() + 1, at.getZ())) {
            misses.add("head in sand, the state said inside_block " + buried.get("inside_block"));
        } else if (insideTool(head) != null) misses.add("with no tool in the bag the state named " + head);
        body.cancel(work);
        JsonObject stopped = body.terminal(work, 200, () -> {});
        if ("completed".equals(stopped.get("status").getAsString())) misses.add("the collection was not interrupted");
        String result = suffocateOut(context, body, body.command("digOut", new JsonObject(), 600), misses);
        return result + " work " + stopped.get("status") + " " + stopped.get("reason");
    }

    private static void freeBodyCases(ClientGameTestContext context, TestServerContext server, BodyIpc body, String only) {
        java.util.List<String> failed = new java.util.ArrayList<>();
        for (String name : FREE_BODY_CASES) {
            if (!only.equals("freeBody") && !only.equals(name)) continue;
            freeBodyReset(context, server, body);
            try {
                String detail = switch (name) {
                    case "freeBodyBoxedMoveTo" -> freeBodyBoxedMoveTo(context, server, body);
                    case "freeBodyGoToSurface" -> freeBodyGoToSurface(context, server, body, 50);
                    case "freeBodySurfaceBeyondScan" -> freeBodyGoToSurface(context, server, body, 70);
                    case "freeBodyPillarDown" -> freeBodyPillarDown(context, server, body);
                    case "freeBodyDigDown" -> freeBodyDigDown(context, server, body);
                    case "freeBodyDigUp" -> freeBodyDigUp(context, server, body);
                    case "freeBodyMoveAwayBoxed" -> freeBodyMoveAwayBoxed(context, server, body);
                    case "freeBodyEngageBehindWall" -> freeBodyEngageBehindWall(context, server, body);
                    case "freeBodyEngageFromSealedCell" -> freeBodyEngageFromSealedCell(context, server, body);
                    default -> throw new AssertionError("unknown case " + name);
                };
                System.out.println("MINEBOT_FREEBODY PASS " + name + " " + detail);
            } catch (AssertionError error) {
                failed.add(name);
                System.out.println("MINEBOT_FREEBODY FAIL " + name + " " + error.getMessage());
            } finally {
                server.runCommand("kill @e[type=!player]");
                freeBodyClear(server);
            }
        }
        check(failed.isEmpty(), "free-movement cases failed: " + failed);
    }

    // Going up in water: out onto the nearest dry ground, as a player swims for the shore.

    /** The surface-in-water cases; "surfaceWater" runs them all and fails if any failed. */
    private static final java.util.List<String> SURFACE_WATER_CASES = java.util.List.of(
        "surfaceWaterUnder", "surfaceWaterAfloat", "surfaceWaterPool");

    private static void surfaceWaterCases(ClientGameTestContext context, TestServerContext server, BodyIpc body, String only) {
        java.util.List<String> failed = new java.util.ArrayList<>();
        server.runCommand("forceload add " + (SEA_X - 48) + " " + (SEA_Z - 48) + " " + (SEA_X + 48) + " " + (SEA_Z + 48));
        for (String name : SURFACE_WATER_CASES) {
            if (!only.equals("surfaceWater") && !only.equals(name)) continue;
            freeBodyReset(context, server, body);
            try {
                String detail = switch (name) {
                    case "surfaceWaterUnder" -> surfaceWaterSea(context, server, body, 20, false);
                    case "surfaceWaterAfloat" -> surfaceWaterSea(context, server, body, 30, true);
                    case "surfaceWaterPool" -> surfaceWaterPool(context, server, body);
                    default -> throw new AssertionError("unknown case " + name);
                };
                System.out.println("MINEBOT_SURFACEWATER PASS " + name + " " + detail);
            } catch (AssertionError error) {
                failed.add(name);
                System.out.println("MINEBOT_SURFACEWATER FAIL " + name + " " + error.getMessage());
            } finally {
                server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
                surfaceWaterClear(server);
            }
        }
        check(failed.isEmpty(), "surface-in-water cases failed: " + failed);
    }

    // A sea in the sky, its water 6 deep from SEA_B up; the pool stands on the arena floor.
    private static final int SEA_X = X + 8, SEA_Z = Z + 8, SEA_B = Y + 30;
    private static final int POOL_X = X + 10, POOL_Z = Z + 8;

    /** Stone all round at the water's level: the shore strip 30 to 34 blocks east of SEA_X, the other sides 31 off. */
    private static void sea(TestServerContext server) {
        server.runCommand(fill(SEA_X - 31, SEA_B - 1, SEA_Z - 31, SEA_X + 34, SEA_B + 5, SEA_Z + 31, "stone"));
        server.runCommand(fill(SEA_X - 30, SEA_B, SEA_Z - 30, SEA_X + 29, SEA_B + 5, SEA_Z + 30, "water"));
    }

    private static void surfaceWaterClear(TestServerContext server) {
        server.runCommand(fill(SEA_X - 31, SEA_B - 1, SEA_Z - 31, SEA_X + 34, SEA_B + 2, SEA_Z + 31, "air"));
        server.runCommand(fill(SEA_X - 31, SEA_B + 3, SEA_Z - 31, SEA_X + 34, SEA_B + 8, SEA_Z + 31, "air"));
        freeBodyClear(server);
    }

    /** (a, b) In the sea {@code shore} blocks from the shore, two blocks under or afloat at the top: go_to_surface stands on the shore. */
    private static String surfaceWaterSea(ClientGameTestContext context, TestServerContext server, BodyIpc body, int shore, boolean afloat) {
        sea(server);
        int x = SEA_X + 30 - shore;
        server.runCommand("tp @p " + x + ".5 " + (afloat ? SEA_B + 5 : SEA_B + 2) + " " + SEA_Z + ".5");
        context.waitFor(client -> client.player.blockPosition().getX() == x && client.player.isInWater()
            && client.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER) != afloat, 200);
        String detail = surfaceWaterAscend(context, body, SEA_B + 6, SEA_X + 30,
            (afloat ? "afloat " : "under water ") + shore + " blocks from the shore");
        return "shore=" + shore + " " + detail;
    }

    /** (c) At the bottom of a 3x3 pool 6 deep, its stone walls one block thick and level with the water: go_to_surface stands on the rim. */
    private static String surfaceWaterPool(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand(fill(POOL_X - 2, Y - 1, POOL_Z - 2, POOL_X + 2, Y + 5, POOL_Z + 2, "stone"));
        server.runCommand(fill(POOL_X - 1, Y, POOL_Z - 1, POOL_X + 1, Y + 5, POOL_Z + 1, "water"));
        server.runCommand("tp @p " + POOL_X + ".5 " + Y + " " + POOL_Z + ".5");
        context.waitFor(client -> client.player.blockPosition().getX() == POOL_X
            && client.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER), 200);
        return surfaceWaterAscend(context, body, Y + 6, POOL_X - 2, "the bottom of a 6-deep pool");
    }

    /**
     * Surfacing is not going ashore: go_to_surface's ascent ends afloat with the
     * head in the air and names the shore; the swim tool's go_ashore then stands
     * the Body on the dry bank.
     */
    private static String surfaceWaterAscend(ClientGameTestContext context, BodyIpc body, int landY, int landX, String where) {
        JsonObject params = new JsonObject();
        params.addProperty("timeout_ticks", 2400);
        JsonObject surfaced = body.command("ascend", params, 2400);
        check("completed".equals(surfaced.get("status").getAsString()) && surfaced.has("afloat")
                && surfaced.get("afloat").getAsBoolean() && surfaced.get("in_water").getAsBoolean()
                && !surfaced.get("submerged").getAsBoolean() && surfaced.get("shore").isJsonArray(),
            "go_to_surface from " + where + " did not end afloat with the shore said: " + ended(surfaced)
                + " message=" + surfaced.get("message"));
        BlockPos afloatAt = feet(context);
        check(context.computeOnClient(client -> client.player.isInWater()),
            "go_to_surface from " + where + " went ashore by itself: at " + afloatAt);
        JsonObject swim = new JsonObject();
        swim.addProperty("goal", "go_ashore");
        JsonObject terminal = body.command("swim", swim, 2400);
        context.waitTicks(10);
        BlockPos at = feet(context);
        boolean dry = context.computeOnClient(client -> client.player.onGround() && !client.player.isInWater());
        check("completed".equals(terminal.get("status").getAsString()) && dry && at.getY() == landY && at.getX() >= landX,
            "go_ashore from " + where + " ended " + ended(terminal) + " at " + at + " on_dry_ground=" + dry
                + " message=" + terminal.get("message"));
        return "afloat=" + afloatAt + " ashore=" + at + " " + ended(terminal);
    }

    // The free-movement cases build west of the arena's other fixtures.
    private static final int FB_X = X + 2, FB_Z = Z + 4;

    /** The columns the cases build (tall ones east of the start, the pillar west), then the arena. */
    private static void freeBodyClear(TestServerContext server) {
        server.runCommand(fill(FB_X + 1, Y - 24, FB_Z - 3, FB_X + 7, Y + 72, FB_Z + 3, "air"));
        server.runCommand(fill(FB_X - 5, Y, FB_Z - 1, FB_X - 3, Y + 32, FB_Z + 1, "air"));
        arena(server);
    }

    private static void freeBodyReset(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty peaceful");
        server.runCommand("time set day");
        server.runCommand("kill @e[type=!player]");
        freeBodyClear(server);
        server.runCommand("clear @p");
        server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().clearFire());
        server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        server.runCommand("give @p minecraft:cobblestone 64");
        server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        context.waitFor(client -> client.player.onGround() && countItem(client, "cobblestone") == 64
            && countItem(client, "diamond_pickaxe") == 1, 200);
    }

    /**
     * What the live client was sent before free movement: a walking-only call
     * cancelled half-way left Baritone's breaking and placing off for every
     * later action, and the Bot's own blocks came as cells never to break.
     * None of it may stop a move.
     */
    private static void liveLeftovers(BodyIpc body, boolean breakingLeftOff, java.util.List<BlockPos> ownBlocks) {
        JsonObject settings = new JsonObject();
        if (breakingLeftOff) {
            settings.addProperty("allow_break", false);
            settings.addProperty("allow_place", false);
        }
        JsonArray cells = new JsonArray();
        for (BlockPos pos : ownBlocks) cells.add(xyz(pos));
        settings.add("protected_positions", cells);
        body.settings(settings);
    }

    private static void clearLeftovers(BodyIpc body) {
        JsonObject settings = new JsonObject();
        settings.addProperty("allow_break", true);
        settings.addProperty("allow_place", true);
        settings.add("protected_positions", new JsonArray());
        body.settings(settings);
    }

    /** The shell of a 1x2 cell around the feet at {@code feet}, built of {@code block}. */
    /** A string field of a fact, or null when it is absent or null. */
    private static String stringOf(JsonObject fact, String key) {
        return fact != null && fact.has(key) && fact.get(key).isJsonPrimitive() ? fact.get(key).getAsString() : null;
    }

    private static java.util.List<BlockPos> sealIn(TestServerContext server, BlockPos feet, String block) {
        server.runCommand(fill(feet.getX() - 1, feet.getY() - 1, feet.getZ() - 1, feet.getX() + 1, feet.getY() + 2, feet.getZ() + 1, block));
        server.runCommand(fill(feet.getX(), feet.getY(), feet.getZ(), feet.getX(), feet.getY() + 1, feet.getZ(), "air"));
        java.util.List<BlockPos> shell = new java.util.ArrayList<>();
        for (BlockPos pos : BlockPos.betweenClosed(feet.offset(-1, -1, -1), feet.offset(1, 2, 1))) {
            if (!(pos.getX() == feet.getX() && pos.getZ() == feet.getZ() && (pos.getY() == feet.getY() || pos.getY() == feet.getY() + 1))) {
                shell.add(pos.immutable());
            }
        }
        return shell;
    }

    private static void standAt(ClientGameTestContext context, TestServerContext server, BlockPos feet) {
        server.runCommand("tp @p " + (feet.getX() + 0.5) + " " + feet.getY() + " " + (feet.getZ() + 0.5));
        try {
            context.waitFor(client -> client.player.onGround() && client.player.blockPosition().equals(feet)
                && client.level.getBlockState(feet).isAir(), 300);
        } catch (AssertionError error) {
            throw new AssertionError("the Body never stood at " + feet + "; it is at " + feet(context), error);
        }
    }

    private static BlockPos feet(ClientGameTestContext context) {
        return context.computeOnClient(client -> client.player.blockPosition());
    }

    private static String ended(JsonObject terminal) {
        return terminal.get("status").getAsString() + " " + (terminal.has("reason") ? terminal.get("reason").getAsString() : "")
            + " path_events=" + terminal.get("path_events");
    }

    /** (a) Sealed in a 1x2 cobblestone box, a move to a point 9 blocks off behind a 3-block stone wall arrives. */
    private static String freeBodyBoxedMoveTo(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        BlockPos goal = start.east(9);
        java.util.List<BlockPos> box = sealIn(server, start, "cobblestone");
        server.runCommand(fill(start.getX() + 3, Y, FB_Z - 8, start.getX() + 5, Y + 5, FB_Z + 8, "stone"));
        standAt(context, server, start);
        liveLeftovers(body, true, box);
        try {
            JsonObject terminal = body.awaitCommand(body.startObjective(
                "near:" + goal.getX() + ":" + goal.getY() + ":" + goal.getZ() + ":1", 2400), 2400);
            BlockPos at = feet(context);
            check("completed".equals(terminal.get("status").getAsString()) && Math.abs(at.getX() - goal.getX()) <= 1
                && Math.abs(at.getZ() - goal.getZ()) <= 1 && Math.abs(at.getY() - goal.getY()) <= 1,
                "the boxed walk ended " + ended(terminal) + " at " + at + ", goal " + goal);
            return "at=" + at + " goal=" + goal + " " + ended(terminal);
        } finally {
            clearLeftovers(body);
        }
    }

    /** (b) From a 1x2 pocket in solid stone {@code depth} blocks under the surface, go_to_surface stands under open sky. */
    private static String freeBodyGoToSurface(ClientGameTestContext context, TestServerContext server, BodyIpc body, int depth) {
        BlockPos start = new BlockPos(FB_X + 4, Y, FB_Z);
        server.runCommand(fill(start.getX() - 2, Y, start.getZ() - 2, start.getX() + 2, Y + depth - 1, start.getZ() + 2, "stone"));
        server.runCommand(fill(start.getX(), Y, start.getZ(), start.getX(), Y + 1, start.getZ(), "air"));
        server.runCommand("give @p minecraft:cobblestone 64");
        context.waitFor(client -> countItem(client, "cobblestone") == 128, 200);
        standAt(context, server, start);
        liveLeftovers(body, false, java.util.List.of());
        try {
            JsonObject params = new JsonObject();
            params.addProperty("timeout_ticks", 5800);
            params.addProperty("make_way", true);
            JsonObject terminal = body.command("ascend", params, 5800);
            context.waitTicks(10);
            BlockPos at = feet(context);
            boolean sky = context.computeOnClient(client -> client.player.onGround() && client.level.canSeeSky(client.player.blockPosition()));
            check("completed".equals(terminal.get("status").getAsString()) && sky && at.getY() >= Y + depth,
                "go_to_surface from " + depth + " blocks down ended " + ended(terminal) + " at " + at + " open_sky=" + sky);
            return "depth=" + depth + " at=" + at + " open_sky=" + sky + " " + ended(terminal);
        } finally {
            clearLeftovers(body);
        }
    }

    /** (c) On top of a 30-block cobblestone pillar, a move to a ground point 10 blocks off arrives. */
    private static String freeBodyPillarDown(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos base = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand(fill(base.getX(), Y, base.getZ(), base.getX(), Y + 29, base.getZ(), "cobblestone"));
        java.util.List<BlockPos> pillar = new java.util.ArrayList<>();
        for (int y = Y; y < Y + 30; y++) pillar.add(new BlockPos(base.getX(), y, base.getZ()));
        BlockPos top = base.above(30), goal = base.east(10);
        standAt(context, server, top);
        liveLeftovers(body, true, pillar);
        try {
            JsonObject terminal = body.awaitCommand(body.startObjective(
                "near:" + goal.getX() + ":" + goal.getY() + ":" + goal.getZ() + ":1", 2400), 2400);
            BlockPos at = feet(context);
            check("completed".equals(terminal.get("status").getAsString()) && Math.abs(at.getX() - goal.getX()) <= 1
                && Math.abs(at.getZ() - goal.getZ()) <= 1 && Math.abs(at.getY() - goal.getY()) <= 1,
                "the walk down from the pillar ended " + ended(terminal) + " at " + at + ", goal " + goal);
            return "at=" + at + " goal=" + goal + " " + ended(terminal);
        } finally {
            clearLeftovers(body);
        }
    }

    /** (d) dig_down 20 blocks from a 1x2 pocket in solid stone arrives. */
    private static String freeBodyDigDown(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X + 4, Y, FB_Z);
        server.runCommand(fill(start.getX() - 2, Y - 23, start.getZ() - 2, start.getX() + 2, Y + 2, start.getZ() + 2, "stone"));
        server.runCommand(fill(start.getX(), Y, start.getZ(), start.getX(), Y + 1, start.getZ(), "air"));
        standAt(context, server, start);
        liveLeftovers(body, true, java.util.List.of());
        try {
            // As Python sends dig_down.
            JsonObject params = new JsonObject();
            params.addProperty("target_y", Y - 20);
            params.addProperty("max_steps", 20);
            params.addProperty("max_clear_fall", 2);
            params.addProperty("timeout_ticks", 2400);
            JsonObject terminal = body.command("digDown", params, 2400);
            BlockPos at = feet(context);
            check("completed".equals(terminal.get("status").getAsString()) && at.getY() == Y - 20,
                "dig_down 20 ended " + ended(terminal) + " at " + at);
            return "at=" + at + " " + ended(terminal);
        } finally {
            clearLeftovers(body);
        }
    }

    /** (e) dig_up 20 blocks through a 1x1 shaft capped by stone arrives. */
    private static String freeBodyDigUp(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X + 4, Y, FB_Z);
        server.runCommand(fill(start.getX() - 2, Y, start.getZ() - 2, start.getX() + 2, Y + 24, start.getZ() + 2, "stone"));
        server.runCommand(fill(start.getX(), Y, start.getZ(), start.getX(), Y + 11, start.getZ(), "air"));
        standAt(context, server, start);
        liveLeftovers(body, true, java.util.List.of());
        try {
            JsonObject params = new JsonObject();
            params.addProperty("target_y", Y + 20);
            params.addProperty("max_steps", 20);
            JsonArray scaffold = new JsonArray();
            for (String block : new String[] {"cobblestone", "cobbled_deepslate", "deepslate", "stone", "dirt", "netherrack"}) scaffold.add(block);
            params.add("scaffold_blocks", scaffold);
            params.addProperty("timeout_ticks", 3000);
            JsonObject terminal = body.command("digUp", params, 3000);
            BlockPos at = feet(context);
            check("completed".equals(terminal.get("status").getAsString()) && at.getY() == Y + 20,
                "dig_up 20 ended " + ended(terminal) + " at " + at);
            return "at=" + at + " " + ended(terminal);
        } finally {
            clearLeftovers(body);
        }
    }

    private static String summonStillZombie(ClientGameTestContext context, TestServerContext server, BlockPos pos) {
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        server.runCommand("summon minecraft:zombie " + pos.getX() + ".5 " + pos.getY() + " " + pos.getZ() + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
            entity -> entity.getType() == net.minecraft.world.entity.EntityType.ZOMBIE && entity.isAlive()).isEmpty(), 200);
        return context.computeOnClient(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
            entity -> entity.getType() == net.minecraft.world.entity.EntityType.ZOMBIE).getFirst().getUUID().toString());
    }

    /**
     * (f) Sealed in a 1x2 box with a zombie (no AI) outside, move_away from it
     * ends at least 6 blocks off. The goal is what Python's move_away sends:
     * any of the points 8 blocks round the Body that lie 6 or more from the zombie.
     */
    private static String freeBodyMoveAwayBoxed(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X, Y, FB_Z);
        java.util.List<BlockPos> box = sealIn(server, start, "cobblestone");
        standAt(context, server, start);
        BlockPos zombieAt = start.east(2);
        summonStillZombie(context, server, zombieAt);
        StringBuilder objective = new StringBuilder("any:");
        for (int i = 0; i < 8; i++) {
            double angle = Math.PI * i / 4;
            BlockPos point = start.offset((int) Math.round(8 * Math.cos(angle)), 0, (int) Math.round(8 * Math.sin(angle)));
            if (Math.hypot(point.getX() - zombieAt.getX(), point.getZ() - zombieAt.getZ()) < 6) continue;
            if (objective.length() > 4) objective.append('|');
            objective.append("near:").append(point.getX()).append(':').append(point.getY()).append(':').append(point.getZ()).append(":0");
        }
        liveLeftovers(body, true, box);
        try {
            JsonObject terminal = body.awaitCommand(body.startObjective(objective.toString(), 1200), 1200);
            double away = context.computeOnClient(client -> client.player.position().distanceTo(
                net.minecraft.world.phys.Vec3.atBottomCenterOf(zombieAt)));
            check(away >= 6.0, "move_away from the boxed zombie ended " + ended(terminal) + " " + String.format("%.1f", away) + " blocks off");
            return "distance=" + String.format("%.1f", away) + " " + ended(terminal);
        } finally {
            clearLeftovers(body);
        }
    }

    /** Function checks of the fight controller; "fightUnit" runs them all and fails if any failed. */
    private static final java.util.List<String> FIGHT_UNIT_CASES = java.util.List.of(
        "fightUnitCalmEnderman", "fightUnitAcrossGap", "fightUnitGhastBelow", "fightUnitFireballBack", "fightUnitGuardIdle", "fightUnitGuardWhileShooting", "fightUnitFallingBlows", "fightUnitRetarget", "fightUnitHuntEndsCircling", "fightUnitPoolAtBack", "fightUnitStruckWhileDrawing", "fightUnitSpearedFromWater", "fightUnitBlowFacts", "fightUnitBlastRun", "fightUnitCirclingMark", "fightUnitNoRushOverEdge", "fightUnitWitchNoGuard", "fightUnitAwayAroundMobs", "fightUnitCausewayFireball", "fightUnitKeysLetGoAtEnd", "fightUnitPaceFacts", "fightUnitOpenCells", "fightUnitShootersFirst", "fightUnitDrownedPool", "fightUnitFlyerOutOfReach", "fightUnitOverheadReach", "fightUnitPerchAcross", "fightUnitFourZombies", "fightUnitBlazeBow", "fightUnitCreeperTrio", "fightUnitFireballWhileDrawing", "fightUnitAwayDownPillar", "fightUnitAwayDownLedge", "fightUnitNoLobAtCreature", "fightUnitCreeperOne", "fightUnitArcherRunIn", "fightUnitCowOnLedge", "fightUnitArcherShield", "fightUnitBlazeShield", "fightUnitArcherInPit", "fightUnitSightLines", "fightUnitCowFleeing", "fightUnitCowFleeingHigh", "fightUnitEngageWaitsAtCloud", "fightUnitTwoWitherSkeletons", "fightUnitTwoWitherSkeletonsFlanked", "fightUnitLavaColumn", "fightUnitBackToNamed");

    private static void fightUnitCases(ClientGameTestContext context, TestServerContext server, BodyIpc body, String only) {
        java.util.List<String> failed = new java.util.ArrayList<>();
        var selected = only.equals("fightUnit") ? FIGHT_UNIT_CASES : java.util.List.of(only.split(","));
        for (String name : selected) {
            freeBodyReset(context, server, body);
            try {
                String detail = switch (name) {
                    case "fightUnitCalmEnderman" -> fightUnitCalmEnderman(context, server, body);
                    case "fightUnitAcrossGap" -> fightUnitAcrossGap(context, server, body);
                    case "fightUnitGhastBelow" -> fightUnitGhastBelow(context, server, body);
                    case "fightUnitFireballBack" -> fightUnitFireballBack(context, server, body);
                    case "fightUnitCausewayFireball" -> fightUnitCausewayFireball(context, server, body);
                    case "fightUnitKeysLetGoAtEnd" -> fightUnitKeysLetGoAtEnd(context, server, body);
                    case "fightUnitPaceFacts" -> fightUnitPaceFacts(context, server, body);
                    case "fightUnitOpenCells" -> fightUnitOpenCells(context, server, body);
                    case "fightUnitShootersFirst" -> fightUnitShootersFirst(context, server, body);
                    case "fightUnitDrownedPool" -> fightUnitDrownedPool(context, server, body);
                    case "fightUnitFlyerOutOfReach" -> fightUnitFlyerOutOfReach(context, server, body);
                    case "fightUnitOverheadReach" -> fightUnitOverheadReach(context, server, body);
                    case "fightUnitPerchAcross" -> fightUnitPerchAcross(context, server, body);
                    case "fightUnitFourZombies" -> fightUnitFourZombies(context, server, body);
                    case "fightUnitBlazeBow" -> fightUnitBlazeBow(context, server, body);
                    case "fightUnitCreeperTrio" -> fightUnitCreeperTrio(context, server, body);
                    case "fightUnitCreeperOne" -> fightUnitCreeperOne(context, server, body);
                    case "fightUnitArcherRunIn" -> fightUnitArcherRunIn(context, server, body);
                    case "fightUnitCowOnLedge" -> fightUnitCowOnLedge(context, server, body);
                    case "fightUnitArcherShield" -> fightUnitArcherShield(context, server, body);
                    case "fightUnitBlazeShield" -> fightUnitBlazeShield(context, server, body, false);
                    case "fightUnitBlazeCrossfire" -> fightUnitBlazeShield(context, server, body, true);
                    case "fightUnitArcherInPit" -> fightUnitArcherInPit(context, server, body);
                    case "fightUnitSightLines" -> fightUnitSightLines(context, server, body);
                    case "fightUnitCowFleeing" -> fightUnitCowFleeing(context, server, body);
                    case "fightUnitCowFleeingHigh" -> fightUnitCowFleeingHigh(context, server, body);
                    case "fightUnitEngageWaitsAtCloud" -> fightUnitEngageWaitsAtCloud(context, server, body);
                    case "fightUnitBlazeVolleyFar" -> fightUnitBlazeVolleyFar(context, server, body);
                    case "fightUnitWalkAround" -> fightUnitWalkAround(context, server, body);
                    case "fightUnitWalkPastPenned" -> fightUnitWalkPastPenned(context, server, body);
                    case "fightUnitMineAround" -> fightUnitMineAround(context, server, body);
                    case "fightUnitMechanismFacts" -> fightUnitMechanismFacts(context, server, body);
                    case "fightUnitBodyBlow" -> fightUnitBodyBlow(context, server, body);
                    case "fightUnitTurnsOnBody" -> fightUnitTurnsOnBody(context, server, body);
                    case "fightUnitBackToNamed" -> fightUnitBackToNamed(context, server, body);
                    case "fightUnitTwoWitherSkeletons" -> fightUnitTwoWitherSkeletons(context, server, body);
                    case "fightUnitTwoWitherSkeletonsFlanked" -> fightUnitTwoWitherSkeletonsFlanked(context, server, body);
                    case "fightUnitLavaColumn" -> fightUnitLavaColumn(context, server, body);
                    case "fightUnitFireballWhileDrawing" -> fightUnitFireballWhileDrawing(context, server, body);
                    case "fightUnitAwayDownPillar" -> fightUnitAwayDownPillar(context, server, body);
                    case "fightUnitAwayDownLedge" -> fightUnitAwayDownLedge(context, server, body);
                    case "fightUnitNoLobAtCreature" -> fightUnitNoLobAtCreature(context, server, body);
                    case "fightUnitGuardIdle" -> fightUnitGuardIdle(context, server, body);
                    case "fightUnitGuardWhileShooting" -> fightUnitGuardWhileShooting(context, server, body);
                    case "fightUnitFallingBlows" -> fightUnitFallingBlows(context, server, body);
                    case "fightUnitRetarget" -> fightUnitRetarget(context, server, body);
                    case "fightUnitHuntEndsCircling" -> fightUnitHuntEndsCircling(context, server, body);
                    case "fightUnitPoolAtBack" -> fightUnitPoolAtBack(context, server, body);
                    case "fightUnitStruckWhileDrawing" -> fightUnitStruckWhileDrawing(context, server, body);
                    case "fightUnitSpearedFromWater" -> fightUnitSpearedFromWater(context, server, body);
                    case "fightUnitBlowFacts" -> fightUnitBlowFacts(context, server, body);
                    case "fightUnitBlastRun" -> fightUnitBlastRun(context, server, body);
                    case "fightUnitCirclingMark" -> fightUnitCirclingMark(context, server, body);
                    case "fightUnitNoRushOverEdge" -> fightUnitNoRushOverEdge(context, server, body);
                    case "fightUnitWitchNoGuard" -> fightUnitWitchNoGuard(context, server, body);
                    case "fightUnitAwayAroundMobs" -> fightUnitAwayAroundMobs(context, server, body);
                    default -> throw new AssertionError("unknown case " + name);
                };
                System.out.println("MINEBOT_FIGHTUNIT PASS " + name + " " + detail);
            } catch (AssertionError error) {
                failed.add(name);
                System.out.println("MINEBOT_FIGHTUNIT FAIL " + name + " " + error.getMessage());
            } finally {
                server.runCommand("kill @e[type=!player]");
                freeBodyClear(server);
            }
        }
        check(failed.isEmpty(), "fight cases failed: " + failed);
    }

    /** The first living entity of a kind near the Body, by id, once the client sees it. */
    private static String waitForKind(ClientGameTestContext context, String kind) {
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
            entity -> kind.equals(BuiltInRegistries.ENTITY_TYPE.getKey(entity.getType()).getPath()) && entity.isAlive()).isEmpty(), 200);
        return context.computeOnClient(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
            entity -> kind.equals(BuiltInRegistries.ENTITY_TYPE.getKey(entity.getType()).getPath())).getFirst().getUUID().toString());
    }

    /** A push during a meal, with the centre of the feet just off a one-wide stair. */
    private static void mealOnStair(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty normal");
        server.runCommand("gamerule minecraft:natural_health_regeneration false");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!minecraft:player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.1 with cooked_mutton 2");
        standAt(context, server, new BlockPos(3, Y, 4));
        server.runCommand("fill -3 81 -1 8 119 8 air");
        server.runCommand("fill -3 80 -1 8 80 8 stone");
        server.runCommand("setblock 3 118 3 cobblestone");
        server.runCommand("setblock 3 119 4 cobblestone");
        server.runCommand("setblock 3 120 5 cobblestone");
        server.runCommand("tp @p 2.98254 120 4.7 0 0");
        server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().getFoodData().setFoodLevel(17));
        context.waitTicks(12);
        check(context.computeOnClient(c -> c.player.onGround() && Math.abs(c.player.getX() - 2.98254) < 0.01
            && c.player.getFoodData().getFoodLevel() == 17), "failed to stage the overhang");
        JsonObject eat = params("item", "cooked_mutton");
        eat.addProperty("mode", "continuous");
        eat.addProperty("ticks", 95);
        String id = body.startCommand("useItem", eat, 160);
        context.waitFor(c -> c.player.isUsingItem() && c.player.getTicksUsingItem() >= 9, 65);
        var before = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().position());
        // The player moved from (311.983,89,2.7) to (311.75,89.21,2.7). Impose the displacement
        // directly to separate physical recovery from threat recognition and projectile timing.
        context.runOnClient(c -> c.player.setDeltaMovement(-0.233, 0.21, 0));
        context.waitTicks(44);
        var end = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().position());
        float hp = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getHealth());
        System.out.println("MINEBOT_STEP mealOnStair before=" + before + " end=" + end + " hp=" + hp);
        check(hp > 0 && end.y >= Y - 1 && Math.abs(end.x - 3.5) < 0.81, "fell from the step during a meal");
        JsonObject result = body.awaitCommand(id, 175);
        int food = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getFoodData().getFoodLevel());
        System.out.println("MINEBOT_STEP mealOnStair food=" + food + " result=" + ended(result));
        check(food > 17 && "item_consumed".equals(result.get("reason").getAsString()), "meal did not resume");

        // Cancelling during the adjustment hands the movement keys back.
        server.runCommand("tp @p 2.82 120 4.7 0 0");
        server.runOnServer(s -> s.getPlayerList().getPlayers().getFirst().getFoodData().setFoodLevel(17));
        context.waitTicks(10);
        String cancelled = body.startCommand("useItem", eat, 160);
        context.waitFor(c -> c.options.keyUp.isDown() && c.options.keyShift.isDown(), 45);
        body.cancel(cancelled);
        body.awaitCommand(cancelled, 80);
        context.waitTicks(5);
        check(context.computeOnClient(c -> !c.options.keyUp.isDown() && !c.options.keyShift.isDown()
            && !c.options.keyUse.isDown() && !c.player.isUsingItem()), "cancelled shuffle left keys down");

        // Solid ground next to the support: keep the chosen stance.
        server.runCommand("setblock 2 119 4 stone");
        server.runCommand("tp @p 2.98254 120 4.7 0 0");
        context.waitTicks(12);
        JsonObject flat = body.awaitCommand(body.startCommand("useItem", eat, 160), 175);
        check("item_consumed".equals(flat.get("reason").getAsString())
            && context.computeOnClient(c -> Math.abs(c.player.getX() - 2.98254) < 0.01
                && Math.abs(c.player.getZ() - 4.7) < 0.01), "unneeded shuffle on firm ground");
        System.out.println("MINEBOT_STEP PASS mealOnStair");
    }

    /** One order, two interruptions by the world, one actual shot after leaving the danger. */
    private static void drawAcrossHazards(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty normal");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!minecraft:player]");
        arena(server);
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.1 with bow");
        server.runCommand("item replace entity @p hotbar.4 with arrow 8");
        standAt(context, server, new BlockPos(3, Y, 4));
        server.runCommand("summon blaze 11.5 120 4.5 {NoAI:1b,PersistenceRequired:1b}");
        String id = waitForKind(context, "blaze");
        JsonObject shoot = params("target_uuid", id);
        shoot.addProperty("weapon", "bow");
        String work = body.startCommand("rangedAttack", shoot, 260);
        for (int i = 0; i < 2; i++) {
            context.waitFor(c -> c.player.isUsingItem() && c.player.getTicksUsingItem() >= 8, 95);
            BlockPos under = feet(context).below();
            server.runCommand("setblock " + under.getX() + " " + under.getY() + " " + under.getZ() + " magma_block");
            context.waitFor(c -> !c.player.isUsingItem() && !c.player.blockPosition().below().equals(under), 65);
        }
        JsonObject end = body.awaitCommand(work, 300);
        context.waitTicks(15);
        int arrows = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getInventory().getItem(4).getCount());
        int wear = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getInventory().getItem(1).getDamageValue());
        float hp = server.computeOnServer(s -> ((net.minecraft.world.entity.LivingEntity)
            s.overworld().getEntity(java.util.UUID.fromString(id))).getHealth());
        JsonObject instinct = lastInstinct(body.state());
        System.out.println("MINEBOT_STEP drawAcrossHazards arrows=" + arrows + " wear=" + wear + " shots=" + end.get("shots")
            + " target_hp=" + hp + " instinct=" + instinct);
        check("arrow_released".equals(end.get("reason").getAsString()) && end.get("shots").getAsInt() == 1
            && arrows == 7 && wear == 1 && hp < 20 && instinct != null && "leave_hurt".equals(instinct.get("kind").getAsString()),
            "one aim across two interruptions did not fire exactly one arrow into the target");
        System.out.println("MINEBOT_STEP PASS drawAcrossHazards");
    }

    /** An interrupted draw reported zero shots, yet spent an arrow. */
    private static void contactCancelDraw(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty normal");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!minecraft:player]");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.1 with bow");
        server.runCommand("item replace entity @p hotbar.4 with arrow 4");
        standAt(context, server, new BlockPos(3, Y, 4));
        server.runCommand("summon blaze 10.5 120 4.5 {NoAI:1b,PersistenceRequired:1b}");
        String id = waitForKind(context, "blaze");
        JsonObject shoot = params("target_uuid", id);
        shoot.addProperty("weapon", "bow");
        String work = body.startCommand("rangedAttack", shoot, 200);
        context.waitFor(c -> c.player.isUsingItem() && c.player.getTicksUsingItem() >= 9, 75);
        body.cancel(work);
        JsonObject end = body.awaitCommand(work, 150);
        context.waitTicks(15);
        int left = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getInventory().getItem(4).getCount());
        float before = server.computeOnServer(s -> ((net.minecraft.world.entity.LivingEntity)
            s.overworld().getEntity(java.util.UUID.fromString(id))).getHealth());
        JsonObject next = body.awaitCommand(body.startCommand("rangedAttack", shoot, 200), 250);
        context.waitTicks(15);
        int after = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getInventory().getItem(4).getCount());
        float hp = server.computeOnServer(s -> ((net.minecraft.world.entity.LivingEntity)
            s.overworld().getEntity(java.util.UUID.fromString(id))).getHealth());
        System.out.println("MINEBOT_FIGHT contactCancelDraw left=" + left + " hp=" + before + " shots=" + end.get("shots")
            + " next=" + next.get("reason") + " left=" + after + " hp=" + hp);
        check("canceled".equals(end.get("status").getAsString()) && left == 4 && before == 20
            && after == 3 && hp < 20 && next.get("shots").getAsInt() == 1, "a canceled draw fired or blocked the next shot");
    }

    /** An explicit target remains first even when another hostile is already within reach. */
    private static void contactFocus(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty normal");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!minecraft:player]");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.1 with iron_sword");
        standAt(context, server, new BlockPos(3, Y, 4));
        server.runCommand("summon husk 1.5 120 4.5 {NoAI:1b,PersistenceRequired:1b}");
        java.util.UUID other = java.util.UUID.fromString(waitForKind(context, "husk"));
        server.runCommand("summon blaze 9.5 120 4.5 {NoAI:1b,PersistenceRequired:1b}");
        String id = waitForKind(context, "blaze");
        JsonObject fight = params("target_uuid", id);
        fight.addProperty("style", "fight");
        fight.addProperty("focus_target", true);
        boolean[] first = {false};
        String work = body.startCommand("engageEntity", fight, 460);
        JsonObject end = body.terminal(work, 520, () -> {
            if (!first[0]) first[0] = server.computeOnServer(s ->
                s.overworld().getEntity(other) instanceof net.minecraft.world.entity.LivingEntity e && e.getHealth() == 20
                && s.overworld().getEntity(java.util.UUID.fromString(id)) instanceof net.minecraft.world.entity.LivingEntity b
                && b.getHealth() < 20);
        });
        System.out.println("MINEBOT_FIGHT contactFocus first=" + first[0] + " end=" + ended(end));
        check(first[0] && goneOnServer(server, id) && goneOnServer(server, other.toString()),
            "focus must precede the group sweep");
    }

    /** Same target and sword, either already in hand or still in the next hotbar slot.
     * Measure the first hit on the server, independently of the number of swings in the receipt. */
    private static void contactSword(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("time set midnight");
        server.runCommand("difficulty normal");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!minecraft:player]");
        boolean hits = true, observed = true;
        for (int slot : new int[]{0, 1}) {
            server.runCommand("clear @p");
            server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
            standAt(context, server, new BlockPos(3, Y, 4));
            context.runOnClient(c -> c.player.getInventory().setSelectedSlot(slot));
            context.waitTicks(20);
            boolean held = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getMainHandItem()
                .is(net.minecraft.world.item.Items.IRON_SWORD));
            check(held == (slot == 1), "wrong hand at start of contact test " + slot);
            server.runCommand("summon blaze 5.5 120 4.5 {NoAI:1b,PersistenceRequired:1b}");
            String id = waitForKind(context, "blaze");
            java.util.UUID uuid = java.util.UUID.fromString(id);
            JsonObject fight = params("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            String work = body.startCommand("engageEntity", fight, 480);
            float[] after = {20};
            JsonObject result = body.terminal(work, 520, () -> {
                if (after[0] == 20) after[0] = server.computeOnServer(s ->
                    s.overworld().getEntity(uuid) instanceof net.minecraft.world.entity.LivingEntity e ? e.getHealth() : 0f);
            });
            System.out.println("MINEBOT_FIGHT contactSword held=" + held + " first=" + (20 - after[0])
                + " reason=" + result.get("reason") + " attacks=" + result.get("attacks")
                + " before=" + result.get("target_initial_health") + " after=" + result.get("target_health")
                + " same=" + result.get("persistent_target") + " observed=" + result.get("damage_observed"));
            hits &= Math.abs(after[0] - 14f) < 0.001f && goneOnServer(server, id);
            observed &= result.has("target_initial_health") && result.get("target_initial_health").getAsFloat() == 20
                && result.get("persistent_target").getAsBoolean() && result.get("damage_observed").getAsBoolean();
            server.runCommand("kill @e[type=blaze]");
            context.waitTicks(22);
        }
        check(hits, "the first swing used the previous hand");
        check(observed, "the receipt lost confirmed melee hits");
    }

    /** Progress around a wall can increase the straight-line distance for over ten seconds. */
    private static void contactDetour(ClientGameTestContext context, TestServerContext server, BodyIpc body, boolean high) {
        server.runCommand("difficulty normal");
        server.runCommand("time set midnight");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!minecraft:player]");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p weapon.mainhand with iron_sword");
        server.runCommand("forceload add -7 -47 16 55");
        server.runCommand("fill -7 119 -47 16 119 55 stone");
        server.runCommand("fill -7 120 -47 16 127 55 air");
        server.runCommand("fill 6 120 -37 6 126 45 stone");
        standAt(context, server, new BlockPos(3, Y, 4));
        server.runCommand("summon zombie 9.5 " + (high ? 130 : 120)
            + " 4.5 {NoAI:1b,NoGravity:1b,PersistenceRequired:1b,IsBaby:0b}");
        String id = waitForKind(context, "zombie");
        JsonObject fight = params("target_uuid", id);
        fight.addProperty("style", "fight");
        fight.addProperty("acquire_radius", 64); // Same call as CombatTransactions.engage_entity.
        fight.addProperty("allow_break", false);
        fight.addProperty("allow_place", false);
        context.waitTicks(15);
        double[] farthest = {0};
        JsonObject end = body.terminal(body.startCommand("engageEntity", fight, 1100), 1160, () ->
            farthest[0] = Math.max(farthest[0], context.computeOnClient(c -> Math.abs(c.player.getZ() - 4.5))));
        System.out.println("MINEBOT_FIGHT contactDetour high=" + high + " zTravel=" + farthest[0] + " reason=" + end.get("reason")
            + " attacks=" + end.get("attacks") + " steps=" + end.get("step_ticks") + " nav=" + end.get("navigation"));
        if (high) {
            check("target_out_of_reach".equals(end.get("reason").getAsString())
                && end.get("attacks").getAsInt() == 0 && !goneOnServer(server, id)
                && end.getAsJsonObject("step_ticks").get("walking").getAsInt() <= 201,
                "walked a detour that still ends out of reach");
            return;
        }
        check(farthest[0] > 41 && "killed".equals(end.get("reason").getAsString())
            && goneOnServer(server, id) && end.get("attacks").getAsInt() > 0, "abandoned an advancing detour");
    }

    /** The target remains alive beyond reach. A hit and a drop from an unrelated cause must differ. */
    private static void contactOutside(ClientGameTestContext context, TestServerContext server, BodyIpc body,
                                       boolean external) {
        server.runCommand("difficulty normal");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!minecraft:player]");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.1 with iron_sword");
        standAt(context, server, new BlockPos(3, Y, 4));
        server.runCommand("summon blaze 5.5 " + (external ? 130 : 120)
            + " 4.5 {NoAI:1b,NoGravity:1b,PersistenceRequired:1b}");
        String id = waitForKind(context, "blaze");
        JsonObject fight = params("target_uuid", id);
        fight.addProperty("style", "fight");
        String work = body.startCommand("engageEntity", fight, 460);
        if (external) {
            context.waitTicks(15);
            server.runCommand("damage @e[type=blaze,limit=1] 4 minecraft:generic");
        } else {
            context.waitFor(c -> !c.level.getEntities(c.player, c.player.getBoundingBox().inflate(12),
                entity -> entity.getStringUUID().equals(id) && entity instanceof net.minecraft.world.entity.LivingEntity e
                    && e.getHealth() < 20).isEmpty(), 80);
            server.runCommand("tp @e[type=blaze,limit=1] 5.5 130 4.5");
        }
        JsonObject end = body.awaitCommand(work, 520);
        System.out.println("MINEBOT_FIGHT contactOutside external=" + external + " reason=" + end.get("reason")
            + " attacks=" + end.get("attacks") + " start=" + end.get("target_initial_health")
            + " hp=" + end.get("target_health") + " observed=" + end.get("damage_observed")
            + " same=" + end.get("persistent_target") + " rise=" + end.get("target_rise"));
        check("failed".equals(end.get("status").getAsString()) && id.equals(end.get("target_id").getAsString())
            && end.get("target_initial_health").getAsFloat() == 20 && end.get("persistent_target").getAsBoolean()
            && end.get("target_rise").getAsDouble() == 10
            && end.get("damage_observed").getAsBoolean() != external
            && Math.abs(end.get("target_health").getAsFloat() - (external ? 16f : 14f)) < 0.001f,
            "the receipt attributed the wrong damage " + ended(end));
    }

    /** Hold the same shooter in aim without a shot in flight. Guarding and closing the last
     * few blocks can happen together, but never over a gap. */
    private static void contactAdvance(ClientGameTestContext context, TestServerContext server, BodyIpc body, boolean gap) {
        server.runCommand("difficulty normal");
        server.runCommand("time set midnight");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!minecraft:player]");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p weapon.offhand with shield");
        server.runCommand("item replace entity @p hotbar.1 with iron_sword");
        if (gap) server.runCommand("fill 4 100 -6 7 119 12 air");
        standAt(context, server, new BlockPos(3, Y, 4));
        server.runCommand("summon skeleton 9.5 120 4.5 {NoAI:1b,PersistenceRequired:1b}");
        server.runCommand("item replace entity @e[type=skeleton,limit=1] weapon.mainhand with bow");
        String id = waitForKind(context, "skeleton");
        server.runOnServer(s -> s.overworld().getEntities(net.minecraft.world.entity.EntityType.SKELETON,
            e -> e.getStringUUID().equals(id)).getFirst().setAggressive(true));
        context.waitTicks(6);
        JsonObject fight = params("target_id", id);
        fight.addProperty("style", "fight");
        String work = body.startCommand("engageEntity", fight, 180);
        context.waitFor(c -> c.player.isBlocking(), 45);
        double start = context.computeOnClient(c -> c.player.getX());
        context.waitTicks(24);
        double moved = context.computeOnClient(c -> c.player.getX()) - start;
        boolean holding = context.computeOnClient(c -> c.player.isBlocking() && c.player.onGround() && c.player.getY() >= Y);
        body.cancel(work);
        JsonObject end = body.awaitCommand(work, 120);
        System.out.println("MINEBOT_FIGHT contactAdvance gap=" + gap + " x=" + start + " moved=" + moved
            + " holding=" + holding + " steps=" + end.get("step_ticks"));
        check(holding && (gap ? start + moved < 4 : moved > 0.5), "wrong footing while guarding the chosen shooter");
    }

    private static boolean goneOnServer(TestServerContext server, String id) {
        return server.computeOnServer(s -> {
            var entity = s.overworld().getEntity(java.util.UUID.fromString(id));
            return entity == null || !entity.isAlive();
        });
    }

    /**
     * A still zombie (no AI, 20 health) two blocks off on open ground, an iron
     * sword in hand: struck standing, it takes four blows; with blows struck
     * falling from a jump (half as hard again) it goes down in three.
     */
    private static String fightUnitFallingBlows(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        BlockPos at = start.east(2);
        server.runCommand("summon minecraft:zombie " + at.getX() + ".5 " + Y + " " + at.getZ() + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b,IsBaby:0b}");
        String id = waitForKind(context, "zombie");
        for (String slot : new String[] {"armor.head", "armor.chest", "armor.legs", "armor.feet", "weapon.mainhand"})
            server.runCommand("item replace entity @e[type=minecraft:zombie] " + slot + " with minecraft:air");
        JsonObject fight = new JsonObject();
        fight.addProperty("target_id", id);
        fight.addProperty("style", "fight");
        fight.addProperty("disengage_health", 0);
        JsonObject terminal = body.command("engageEntity", fight, 1200);
        int attacks = terminal.has("attacks") ? terminal.get("attacks").getAsInt() : -1;
        int falling = terminal.has("falling_blows") ? terminal.get("falling_blows").getAsInt() : 0;
        boolean gone = goneOnServer(server, id);
        check(gone && attacks >= 1 && attacks <= 3 && falling >= 1, "a still zombie with an iron sword: gone=" + gone
            + " attacks=" + attacks + " falling_blows=" + falling + " " + ended(terminal));
        // Each tick of the fight is put down to one step: the blows struck
        // show among them, and the ticks add up to no more than the call's 1200.
        JsonObject steps = terminal.has("step_ticks") ? terminal.getAsJsonObject("step_ticks") : new JsonObject();
        int stepped = steps.entrySet().stream().mapToInt(entry -> entry.getValue().getAsInt()).sum();
        check(steps.has("swung") && stepped >= attacks && stepped <= 1200, "step_ticks " + steps);
        return "attacks=" + attacks + " falling_blows=" + falling + " step_ticks=" + steps;
    }

    /**
     * A fight with one still zombie is given another one mid-fight: the same
     * action takes the new target where it stands and kills it while the
     * first still lives. A retarget for an action not running is refused.
     */
    private static String fightUnitRetarget(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        BlockPos east = start.east(2), west = start.west(2);
        server.runCommand("summon minecraft:zombie " + east.getX() + ".5 " + Y + " " + east.getZ() + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b,IsBaby:0b,Tags:[\"first\"]}");
        server.runCommand("summon minecraft:zombie " + west.getX() + ".5 " + Y + " " + west.getZ() + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b,IsBaby:0b,Tags:[\"second\"]}");
        context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(8),
            entity -> entity.getType() == net.minecraft.world.entity.EntityType.ZOMBIE).size() >= 2, 200);
        String first = server.computeOnServer(s -> s.overworld().getEntities(net.minecraft.world.entity.EntityType.ZOMBIE,
            entity -> entity.entityTags().contains("first")).getFirst().getUUID().toString());
        String second = server.computeOnServer(s -> s.overworld().getEntities(net.minecraft.world.entity.EntityType.ZOMBIE,
            entity -> entity.entityTags().contains("second")).getFirst().getUUID().toString());
        JsonObject fight = new JsonObject();
        fight.addProperty("target_id", first);
        fight.addProperty("style", "fight");
        fight.addProperty("disengage_health", 0);
        String work = body.startCommand("engageEntity", fight, 1200);
        context.waitTicks(15);
        JsonObject wrong = new JsonObject();
        wrong.addProperty("action_id", "no-such-action");
        wrong.addProperty("target_id", second);
        JsonObject refused = body.control("retarget", wrong);
        JsonObject swap = new JsonObject();
        swap.addProperty("action_id", work);
        swap.addProperty("target_id", second);
        JsonObject reply = body.control("retarget", swap);
        boolean secondGoneFirst = false;
        for (int tick = 0; tick < 200; tick++) {
            context.waitTicks(1);
            if (goneOnServer(server, second)) {
                secondGoneFirst = !goneOnServer(server, first);
                break;
            }
        }
        JsonObject terminal = body.terminal(work, 1200, () -> {});
        boolean ok = reply.has("ok") && reply.get("ok").getAsBoolean();
        boolean refusedOk = refused.has("ok") && !refused.get("ok").getAsBoolean()
            && "action_not_active".equals(refused.has("reason") ? refused.get("reason").getAsString() : "");
        int retargets = terminal.has("retargets") ? terminal.get("retargets").getAsInt() : 0;
        check(ok && refusedOk && secondGoneFirst && retargets == 1, "retarget mid-fight: reply=" + reply
            + " refused=" + refused + " second_gone_first=" + secondGoneFirst + " retargets=" + retargets + " " + ended(terminal));
        check(!terminal.get("persistent_target").getAsBoolean(), "retarget borrowed the first victim's observations");
        return "second_gone_first=" + secondGoneFirst + " " + ended(terminal);
    }

    /**
     * The legs circling (keep_moving) when the Body is sent after a cow: the
     * circle ends with a movement_ended notice (reason hunt), the cow is
     * killed, and the legs stand afterwards instead of walking off.
     */
    private static String fightUnitHuntEndsCircling(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set noon");
        server.runCommand("difficulty easy");
        JsonObject circle = movement("keep_moving", 6);
        circle.addProperty("sprint", false);
        body.command("setMovement", circle, 40);
        context.waitTicks(30);
        BlockPos at = start.east(4);
        server.runCommand("summon minecraft:cow " + at.getX() + ".5 " + Y + " " + at.getZ() + ".5 {PersistenceRequired:1b}");
        String id = waitForKind(context, "cow");
        JsonObject hunt = new JsonObject();
        hunt.addProperty("target_id", id);
        hunt.addProperty("style", "fight");
        hunt.addProperty("disengage_health", 0);
        String work = body.startCommand("engageEntity", hunt, 1200);
        JsonObject ended = body.bodyEvent("movement_ended", 200, () -> {});
        JsonObject terminal = body.terminal(work, 1200, () -> {});
        JsonObject data = ended.has("data") && ended.get("data").isJsonObject() ? ended.getAsJsonObject("data") : ended;
        String reason = data.has("reason") ? data.get("reason").getAsString() : "";
        boolean gone = goneOnServer(server, id);
        net.minecraft.world.phys.Vec3 after = context.computeOnClient(client -> client.player.position());
        context.waitTicks(40);
        double walked = context.computeOnClient(client -> client.player.position().distanceTo(after));
        String mode = body.state().getAsJsonObject("movement").get("mode").getAsString();
        check("hunt".equals(reason) && gone && "stand".equals(mode) && walked < 1.5, "a hunt while circling: movement_ended="
            + reason + " cow_gone=" + gone + " legs=" + mode + " walked_after=" + String.format("%.2f", walked) + " " + ended(terminal));
        return "movement_ended=" + reason + " " + ended(terminal);
    }

    /**
     * Three zombies come on from the land side, a pool of lava flush with the
     * ground at the Body's heels (0.7 of ground behind it): the Body kills them with a
     * wooden sword, stepping back from their blows and taking some, and
     * neither its own steps nor their blows put it in the pool or set it
     * burning.
     */
    private static String fightUnitPoolAtBack(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(X - 1, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:wooden_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        server.runCommand(fill(X - 5, Y - 1, FB_Z - 3, X - 3, Y - 1, FB_Z + 3, "lava"));
        standAt(context, server, start);
        // At the pool's lip, as a blow had left the Body: 0.7 of ground behind.
        server.runCommand("tp @p " + (X - 1.3) + " " + Y + " " + (FB_Z + 0.5) + " -90 0");
        context.waitTicks(5);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        server.runCommand("effect give @p minecraft:resistance infinite 2 true");
        try {
            for (BlockPos at : new BlockPos[] {start.east(3), start.east(3).north(2), start.east(3).south(2)})
                server.runCommand("summon minecraft:zombie " + at.getX() + ".5 " + Y + " " + at.getZ() + ".5 {Silent:1b,PersistenceRequired:1b,IsBaby:0b,Tags:[\"edge\"]}");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(12),
                entity -> entity.getType() == net.minecraft.world.entity.EntityType.ZOMBIE).size() >= 3, 200);
            for (String slot : new String[] {"armor.head", "armor.chest", "armor.legs", "armor.feet", "weapon.mainhand"})
                server.runCommand("item replace entity @e[type=minecraft:zombie] " + slot + " with minecraft:air");
            String id = waitForKind(context, "zombie");
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            int[] burnTicks = {0}, hitsTaken = {0};
            float[] lastHealth = {20.0f};
            String work = body.startCommand("engageEntity", fight, 1600);
            JsonObject terminal = body.terminal(work, 1600, () -> {
                float[] now = server.computeOnServer(s -> {
                    var player = s.getPlayerList().getPlayers().get(0);
                    return new float[] {player.isInLava() || player.isOnFire() ? 1.0f : 0.0f, player.getHealth()};
                });
                if (now[0] > 0.0f) burnTicks[0]++;
                if (now[1] < lastHealth[0] - 0.01f) hitsTaken[0]++;
                lastHealth[0] = now[1];
            });
            int left = server.computeOnServer(s -> s.overworld().getEntities(net.minecraft.world.entity.EntityType.ZOMBIE,
                entity -> entity.isAlive() && entity.entityTags().contains("edge")).size());
            int kite = terminal.has("kite_ticks") ? terminal.get("kite_ticks").getAsInt() : 0;
            String said = "zombies_left=" + left + " burning_ticks=" + burnTicks[0] + " hits_taken=" + hitsTaken[0]
                + " kite_ticks=" + kite + " " + ended(terminal);
            check(left == 0 && burnTicks[0] == 0 && (hitsTaken[0] >= 1 || kite >= 10), "three zombies with a pool at the Body's back: " + said);
            return said;
        } finally {
            server.runCommand("effect clear @p");
        }
    }

    /**
     * Shooting a still mark twelve blocks off while a zombie walks up and
     * strikes: the shots stop at the first blow, and the action says which
     * mob struck and how near it stood, instead of drawing on blow after blow.
     */
    private static String fightUnitStruckWhileDrawing(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        server.runCommand("item replace entity @p hotbar.1 with minecraft:bow");
        server.runCommand("give @p minecraft:arrow 16");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        BlockPos mark = start.east(12), striker = start.west(3);
        server.runCommand("summon minecraft:zombie " + mark.getX() + ".5 " + Y + " " + mark.getZ() + ".5 {NoAI:1b,Silent:1b,Invulnerable:1b,PersistenceRequired:1b,Tags:[\"mark\"]}");
        server.runCommand("summon minecraft:zombie " + striker.getX() + ".5 " + Y + " " + striker.getZ() + ".5 {Silent:1b,PersistenceRequired:1b,IsBaby:0b,Tags:[\"striker\"]}");
        context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
            entity -> entity.getType() == net.minecraft.world.entity.EntityType.ZOMBIE).size() >= 2, 200);
        for (String slot : new String[] {"armor.head", "armor.chest", "armor.legs", "armor.feet", "weapon.mainhand"})
            server.runCommand("item replace entity @e[type=minecraft:zombie,tag=striker] " + slot + " with minecraft:air");
        String target = server.computeOnServer(s -> s.overworld().getEntities(net.minecraft.world.entity.EntityType.ZOMBIE,
            entity -> entity.entityTags().contains("mark")).getFirst().getUUID().toString());
        String struck = server.computeOnServer(s -> s.overworld().getEntities(net.minecraft.world.entity.EntityType.ZOMBIE,
            entity -> entity.entityTags().contains("striker")).getFirst().getUUID().toString());
        JsonObject shoot = new JsonObject();
        shoot.addProperty("target_id", target);
        shoot.addProperty("weapon", "bow");
        shoot.addProperty("expected_shots", 8);
        float[] lowest = {20.0f};
        String work = body.startCommand("rangedAttack", shoot, 900);
        JsonObject terminal = body.terminal(work, 900, () -> lowest[0] = Math.min(lowest[0],
            server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth())));
        String by = terminal.has("struck_by") ? terminal.getAsJsonObject("struck_by").get("id").getAsString() : "";
        int shots = terminal.has("shots") ? terminal.get("shots").getAsInt() : -1;
        check("struck_in_reach".equals(terminal.get("reason").getAsString()) && struck.equals(by) && shots < 8,
            "shooting while a zombie strikes: " + ended(terminal) + " struck_by=" + terminal.get("struck_by")
            + " shots=" + shots + " lowest_health=" + lowest[0]);
        return "struck_by=" + terminal.get("struck_by") + " shots=" + shots + " lowest_health=" + lowest[0];
    }

    /**
     * A drowned with a trident at the bottom of a pool five blocks deep, the
     * Body on the bank: the fight kills it, or ends saying why it cannot
     * (struck out of reach, no route), before more than three throws land.
     */
    private static String fightUnitSpearedFromWater(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(X + 5, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        server.runCommand(fill(X + 7, Y - 6, FB_Z - 3, X + 13, Y - 1, FB_Z + 3, "stone"));
        server.runCommand(fill(X + 8, Y - 5, FB_Z - 2, X + 12, Y - 1, FB_Z + 2, "water"));
        try {
            standAt(context, server, start);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            server.runCommand("summon minecraft:drowned " + (X + 10) + ".5 " + (Y - 5) + " " + FB_Z + ".5 {Silent:1b,PersistenceRequired:1b,IsBaby:0b}");
            String id = waitForKind(context, "drowned");
            server.runCommand("item replace entity @e[type=minecraft:drowned] weapon.mainhand with minecraft:trident");
            context.waitTicks(20);
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            int[] hits = {0};
            float[] last = {20.0f};
            String work = body.startCommand("engageEntity", fight, 1800);
            JsonObject terminal = body.terminal(work, 1800, () -> {
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
                if (now < last[0] - 0.01f) hits[0]++;
                last[0] = now;
            });
            String reason = terminal.get("reason").getAsString();
            boolean gone = goneOnServer(server, id);
            String said = "reason=" + reason + " gone=" + gone + " hits_taken=" + hits[0] + " " + ended(terminal);
            check((gone || java.util.Set.of("struck_out_of_reach", "no_route_found", "target_out_of_reach").contains(reason)) && hits[0] <= 3,
                "a drowned throwing from deep water: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:trident]");
            server.runCommand(fill(X + 7, Y - 6, FB_Z - 3, X + 13, Y - 3, FB_Z + 3, "air"));
        }
    }

    /**
     * A pool four blocks deep at night, its edge a step and a half from the
     * Body on the bank, two drowned in it and one of them with a trident: a
     * shore as a player meets it, with an iron sword and iron armour. The
     * Body kills both and takes few of the trident's throws. Every half
     * second the Body's place and health and the drowned's places go to the
     * log ([drowned-pool]).
     */
    private static String fightUnitDrownedPool(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int bx = X + 1, bz = FB_Z;
        BlockPos start = new BlockPos(bx, Y, bz);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        String[][] armour = {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
            {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}};
        for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:" + piece[1]);
        server.runCommand(fill(bx - 4, Y, bz - 8, bx + 14, Y + 4, bz + 8, "air"));
        server.runCommand(fill(bx - 4, Y - 6, bz - 8, bx + 14, Y - 1, bz + 8, "stone"));
        server.runCommand(fill(bx + 2, Y - 4, bz - 6, bx + 12, Y - 1, bz + 6, "water"));
        try {
            standAt(context, server, start);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            server.runCommand("summon minecraft:drowned " + (bx + 7) + ".5 " + (Y - 3) + " " + (bz - 2) + ".5 {PersistenceRequired:1b,IsBaby:0b,Tags:['spear']}");
            server.runCommand("summon minecraft:drowned " + (bx + 8) + ".5 " + (Y - 3) + " " + (bz + 3) + ".5 {PersistenceRequired:1b,IsBaby:0b,Tags:['bare']}");
            server.runCommand("item replace entity @e[type=minecraft:drowned,tag=spear] weapon.mainhand with minecraft:trident");
            server.runCommand("item replace entity @e[type=minecraft:drowned,tag=bare] weapon.mainhand with minecraft:air");
            server.runCommand("item replace entity @e[type=minecraft:drowned] weapon.offhand with minecraft:air");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(20),
                e -> e.getType() == net.minecraft.world.entity.EntityType.DROWNED).size() >= 2, 200);
            context.waitTicks(10);
            String[] ids = {taggedUuid(server, "spear"), taggedUuid(server, "bare")};
            int[] hits = {0};
            float[] last = {20.0f}, lowest = {20.0f};
            long[] begun = {server.computeOnServer(s -> s.overworld().getGameTime())}, seen = {-1};
            double[] spearFrom = {bx + 7.5, bz - 1.5}, slid = {0.0};
            StringBuilder hitAt = new StringBuilder();
            Runnable sample = () -> {
                String line = server.computeOnServer(s -> {
                    var p = s.getPlayerList().getPlayers().get(0);
                    long t = s.overworld().getGameTime() - begun[0];
                    StringBuilder b = new StringBuilder("t=" + t + String.format(" body %.1f,%.1f,%.1f%s h%.1f",
                        p.getX(), p.getY(), p.getZ(), p.isInWater() ? " in-water" : "", p.getHealth()));
                    for (net.minecraft.world.entity.Entity e : s.overworld().getAllEntities()) {
                        for (String tag : new String[] {"spear", "bare"}) {
                            if (e.entityTags().contains(tag) && e.isAlive() && e instanceof net.minecraft.world.entity.LivingEntity living) {
                                b.append(String.format(" %s %.1f,%.1f,%.1f h%.0f", tag, e.getX(), e.getY(), e.getZ(), living.getHealth()));
                                if (tag.equals("spear")) slid[0] = Math.max(slid[0], Math.hypot(e.getX() - spearFrom[0], e.getZ() - spearFrom[1]));
                            }
                        }
                    }
                    return b.toString();
                });
                long t = Long.parseLong(line.substring(2, line.indexOf(' ')));
                line += context.computeOnClient(c -> String.format(java.util.Locale.ROOT,
                    " | up=%s sprint=%s sneak=%s jump=%s swimming=%s sprinting=%s pitch=%.0f air=%d",
                    c.options.keyUp.isDown(), c.options.keySprint.isDown(), c.options.keyShift.isDown(),
                    c.options.keyJump.isDown(), c.player.isSwimming(), c.player.isSprinting(), c.player.getXRot(),
                    c.player.getAirSupply()));
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
                if (now < last[0] - 0.01f) {
                    hits[0]++;
                    hitAt.append(' ').append(t);
                    System.out.println("[drowned-pool] HIT " + line);
                }
                last[0] = now;
                lowest[0] = Math.min(lowest[0], now);
                if (t / 5 != seen[0]) {
                    seen[0] = t / 5;
                    System.out.println("[drowned-pool] " + line);
                }
            };
            StringBuilder ends = new StringBuilder();
            for (String id : ids) {
                if (goneOnServer(server, id)) continue;
                JsonObject fight = new JsonObject();
                fight.addProperty("target_id", id);
                fight.addProperty("style", "fight");
                fight.addProperty("disengage_health", 0);
                String work = body.startCommand("engageEntity", fight, 1800);
                JsonObject terminal = body.terminal(work, 1800, sample);
                ends.append(" [").append(ended(terminal)).append(" steps=").append(terminal.get("step_ticks")).append(']');
            }
            boolean bothGone = goneOnServer(server, ids[0]) && goneOnServer(server, ids[1]);
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun[0];
            String said = "both_gone=" + bothGone + " hits_taken=" + hits[0] + " at" + hitAt + " lowest=" + lowest[0]
                + String.format(java.util.Locale.ROOT, " spear_slid=%.1f", slid[0]) + " ticks=" + took + ends;
            check(bothGone && hits[0] <= 3, "two drowned in a deep pool, one with a trident: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:drowned]");
            server.runCommand("kill @e[type=minecraft:trident]");
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:air");
            server.runCommand(fill(bx - 4, Y - 6, bz - 8, bx + 14, Y - 1, bz + 8, "air"));
            server.runCommand(fill(X - 6, Y - 2, Math.max(Z - 6, bz - 8), X + 14, Y - 1, Math.min(Z + 12, bz + 8), "stone"));
        }
    }

    private static String taggedUuid(TestServerContext server, String tag) {
        return server.computeOnServer(s -> {
            for (net.minecraft.world.entity.Entity e : s.overworld().getAllEntities()) {
                if (e.entityTags().contains(tag)) return e.getStringUUID();
            }
            return "";
        });
    }

    /**
     * A husk held still in the air straight over the Body, the bottom of its
     * box 3.5 blocks above the Body's eyes: near enough across, out of reach
     * by its height alone, on flat ground with no higher cell about. The
     * fight puts a block under the Body's feet, strikes from on it and kills
     * the husk.
     */
    /** A husk standing on a two-block perch 9 blocks off, no block in the bag:
     * the ground beside the perch brings it within a blow, and the Body walks
     * there and kills it. */
    private static String fightUnitPerchAcross(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p hotbar.2 with minecraft:air");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        server.runCommand(fill(cx - 4, Y - 1, cz - 5, cx + 13, Y - 1, cz + 5, "stone"));
        server.runCommand(fill(cx - 4, Y, cz - 5, cx + 13, Y + 6, cz + 5, "air"));
        server.runCommand(fill(cx + 9, Y, cz, cx + 9, Y + 1, cz, "stone"));
        try {
            standAt(context, server, new BlockPos(cx, Y, cz));
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("difficulty easy");
            server.runCommand("time set noon");
            server.runCommand("summon minecraft:husk " + (cx + 9) + ".5 " + (Y + 2) + " " + cz
                + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b,Tags:['perched']}");
            String id = waitForKind(context, "husk");
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            JsonObject terminal = body.terminal(body.startCommand("engageEntity", fight, 900), 900, () -> { });
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            JsonObject data = terminal.has("data") && terminal.get("data").isJsonObject() ? terminal.getAsJsonObject("data") : terminal;
            String reason = data.has("reason") ? data.get("reason").getAsString() : "?";
            int attacks = data.has("attacks") ? data.get("attacks").getAsInt() : 0;
            String said = String.format(java.util.Locale.ROOT, "reason=%s attacks=%d ticks=%d body=%s gone=%s", reason, attacks, took,
                context.computeOnClient(client -> client.player.blockPosition().offset(-cx, -Y, -cz).toShortString()), goneOnServer(server, id));
            check(goneOnServer(server, id) && "killed".equals(reason), "a husk on a perch 9 blocks off: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:husk]");
            server.runCommand(fill(cx + 9, Y, cz, cx + 9, Y + 1, cz, "air"));
        }
    }

    private static String fightUnitOverheadReach(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        BlockPos start = new BlockPos(cx, Y, cz);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p hotbar.2 with minecraft:dirt 16");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        server.runCommand(fill(cx - 5, Y - 1, cz - 5, cx + 5, Y - 1, cz + 5, "stone"));
        server.runCommand(fill(cx - 5, Y, cz - 5, cx + 5, Y + 8, cz + 5, "air"));
        try {
            standAt(context, server, start);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("difficulty easy");
            server.runCommand("time set noon");
            double eye = context.computeOnClient(client -> client.player.getEyeY());
            server.runCommand(String.format(java.util.Locale.ROOT,
                "summon minecraft:husk %.2f %.3f %.2f {NoAI:1b,NoGravity:1b,Silent:1b,PersistenceRequired:1b,Tags:['overhead']}",
                cx + 0.5, eye + 3.5, cz + 0.5));
            String id = waitForKind(context, "husk");
            double gap = context.computeOnClient(client -> {
                for (var e : client.level.getEntities(client.player, client.player.getBoundingBox().inflate(8)))
                    if (e.getStringUUID().equals(id)) return Math.sqrt(e.getBoundingBox().distanceToSqr(client.player.getEyePosition()));
                return -1.0;
            });
            check(gap > 3.4 && gap < 3.6, "the husk is not held 3.5 blocks above the eyes: " + gap);
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            JsonObject terminal = body.terminal(body.startCommand("engageEntity", fight, 900), 900, () -> { });
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            JsonObject data = terminal.has("data") && terminal.get("data").isJsonObject() ? terminal.getAsJsonObject("data") : terminal;
            String reason = data.has("reason") ? data.get("reason").getAsString() : "?";
            int rose = data.has("rose_for_reach") ? data.get("rose_for_reach").getAsInt() : 0;
            int attacks = data.has("attacks") ? data.get("attacks").getAsInt() : 0;
            String said = String.format(java.util.Locale.ROOT, "gap=%.2f reason=%s rose_for_reach=%d attacks=%d ticks=%d body_y=%d gone=%s",
                gap, reason, rose, attacks, took, context.computeOnClient(client -> client.player.getBlockY() - Y), goneOnServer(server, id));
            check(goneOnServer(server, id) && "killed".equals(reason) && rose == 1, "a husk held over the Body's head: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[tag=overhead]");
            server.runCommand(fill(cx - 5, Y, cz - 5, cx + 5, Y + 8, cz + 5, "air"));
        }
    }

    /** A fight command can cross open ground. Bridging a gap to reach a mob needs a placement request. */
    private static String fightUnitAcrossGap(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int y = Y + 20, x = X + 4, z = FB_Z;
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("give @p minecraft:netherrack 64");
        server.runCommand("time set midnight");
        server.runCommand("difficulty normal");
        server.runCommand(fill(x - 2, y - 1, z - 1, x, y - 1, z + 1, "stone"));
        server.runCommand(fill(x + 9, y - 1, z - 1, x + 11, y - 1, z + 1, "stone"));
        try {
            standAt(context, server, new BlockPos(x, y, z));
            server.runCommand("summon minecraft:zombie " + (x + 10.5) + " " + y + " " + (z + 0.5)
                + " {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", waitForKind(context, "zombie"));
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            String first = body.startCommand("engageEntity", fight, 320);
            JsonObject stopped = body.awaitCommand(first, 380);
            int edits = body.worldEdits(first).size();
            check(edits == 0 && feet(context).getY() == y && "failed".equals(stopped.get("status").getAsString()),
                "a melee approach changed the gap: edits=" + edits + " " + ended(stopped));
            fight.addProperty("allow_place", true);
            String next = body.startCommand("engageEntity", fight, 480);
            JsonObject crossed = body.awaitCommand(next, 540);
            int placed = body.worldEdits(next).size();
            check(placed > 0 && feet(context).getY() == y && "killed".equals(crossed.get("reason").getAsString()),
                "bridging when requested: " + ended(crossed));
            return "default_edits=" + edits + " requested_edits=" + placed + " " + ended(stopped);
        } finally {
            server.runCommand(fill(x - 2, y - 1, z - 2, x + 11, y + 1, z + 2, "air"));
        }
    }

    /** Aim with a bow and arrows available. The target is stationary to isolate aim. */
    private static String fightUnitGhastBelow(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(X, Y + 27, FB_Z);
        String ledge = X + " " + (start.getY() - 1) + " " + FB_Z;
        server.runCommand("setblock " + ledge + " minecraft:stone");
        server.runCommand("item replace entity @p hotbar.1 with minecraft:bow");
        server.runCommand("give @p minecraft:arrow 8");
        server.runCommand("difficulty normal");
        try {
            standAt(context, server, start);
            server.runCommand("summon minecraft:ghast " + (X + 29.5) + " " + (Y + 4) + " " + (FB_Z + 0.5)
                + " {NoAI:1b,Silent:1b,PersistenceRequired:1b,Tags:['low_flyer']}");
            String id = server.computeOnServer(s -> s.overworld().getEntities(net.minecraft.world.entity.EntityType.GHAST,
                e -> e.entityTags().contains("low_flyer")).getFirst().getUUID().toString());
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(40),
                e -> e.getUUID().toString().equals(id)).size() == 1, 200);
            JsonObject shoot = new JsonObject();
            shoot.addProperty("target_id", id);
            shoot.addProperty("weapon", "bow");
            shoot.addProperty("expected_shots", 4);
            shoot.addProperty("max_range", 64);
            JsonObject terminal = body.terminal(body.startCommand("rangedAttack", shoot, 600), 600, () -> {});
            context.waitTicks(30);
            boolean killed = goneOnServer(server, id);
            String detail = "ghast_killed=" + killed + " shots=" + terminal.get("shots") + " " + ended(terminal);
            check(killed && feet(context).equals(start), "shooting down from a ledge: " + detail);
            return detail;
        } finally {
            server.runCommand("kill @e[tag=low_flyer]");
            server.runCommand("clear @p minecraft:arrow");
            server.runCommand("setblock " + ledge + " minecraft:air");
        }
    }

    /**
     * A ghast that does nothing of itself is carried round a circle six
     * blocks off and nine up, as the dragon circles the island: the walk
     * under it never ends and never brings it within a blow. The fight ends
     * long before its deadline, saying the target is out of reach and how
     * high and how far across it is.
     */
    private static String fightUnitFlyerOutOfReach(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(X + 4, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("difficulty easy");
        double cx = X + 4.5, cz = FB_Z + 0.5;
        server.runCommand("summon minecraft:ghast " + (cx + 6) + " " + (Y + 9) + " " + cz + " {NoAI:1b,Silent:1b,PersistenceRequired:1b,Tags:['flyer']}");
        try {
            String id = waitForKind(context, "ghast");
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            long[] step = {-1};
            String work = body.startCommand("engageEntity", fight, 900);
            JsonObject terminal = body.terminal(work, 900, () -> {
                long t = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
                if (t / 10 != step[0]) {
                    step[0] = t / 10;
                    double a = step[0] * 0.35;
                    server.runCommand(String.format(java.util.Locale.ROOT, "tp @e[tag=flyer] %.2f %d %.2f",
                        cx + 6 * Math.cos(a), Y + 9, cz + 6 * Math.sin(a)));
                }
            });
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            String reason = terminal.has("reason") ? terminal.get("reason").getAsString() : "";
            String said = "reason=" + reason + " ticks=" + took + " rise=" + terminal.get("target_rise")
                + " across=" + terminal.get("target_across") + " " + ended(terminal);
            check("target_out_of_reach".equals(reason) && took <= 360 && terminal.has("target_rise"),
                "a flyer circling out of reach: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[tag=flyer]");
        }
    }

    /**
     * Two blazes eight blocks off on either side, two above the ground, shot
     * with a bow one arrow an action, the Body standing between actions as it
     * does while the next choice is made: the fireballs taken until both die.
     * In a fortress hall laid out the same way nearly every fight took the
     * first volley about four seconds in, standing or at the start of a draw.
     */
    private static String fightUnitBlazeBow(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 2, cz = FB_Z;
        BlockPos start = new BlockPos(cx, Y, cz);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:bow");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        server.runCommand("give @p minecraft:arrow 64");
        String[][] armour = {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
            {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}};
        for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:" + piece[1]);
        try {
            standAt(context, server, start);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            server.runCommand("summon minecraft:blaze " + (cx + 7) + ".5 " + (Y + 2) + " " + (cz + 5)
                + ".5 {PersistenceRequired:1b,Tags:['b0']}");
            server.runCommand("summon minecraft:blaze " + (cx - 7) + ".5 " + (Y + 2) + " " + (cz - 4)
                + ".5 {PersistenceRequired:1b,Tags:['b1']}");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
                e -> e.getType() == net.minecraft.world.entity.EntityType.BLAZE).size() >= 2, 200);
            String[] ids = {taggedUuid(server, "b0"), taggedUuid(server, "b1")};
            int[] fireballs = {0}, burns = {0};
            float[] last = {20.0f}, lowest = {20.0f};
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            StringBuilder hitAt = new StringBuilder();
            String[] phase = {"idle"};
            Runnable sample = () -> {
                String line = server.computeOnServer(s -> {
                    var p = s.getPlayerList().getPlayers().get(0);
                    long t = s.overworld().getGameTime() - begun;
                    var src = p.getLastDamageSource();
                    StringBuilder b = new StringBuilder("t=" + t + String.format(java.util.Locale.ROOT, " body %.2f,%.2f h%.2f using=%s src=%s",
                        p.getX() - cx, p.getZ() - cz, p.getHealth(), p.isUsingItem(), src == null ? "-" : src.getMsgId()));
                    for (net.minecraft.world.entity.Entity e : s.overworld().getAllEntities()) {
                        if (e.getType() == net.minecraft.world.entity.EntityType.BLAZE && e.isAlive())
                            b.append(String.format(java.util.Locale.ROOT, " blaze %.1f,%.1f,%.1f lit=%s", e.getX() - cx, e.getY() - Y, e.getZ() - cz, e.isOnFire()));
                        if (e.getType() == net.minecraft.world.entity.EntityType.SMALL_FIREBALL)
                            b.append(String.format(java.util.Locale.ROOT, " ball %.1f,%.1f,%.1f", e.getX() - cx, e.getY() - Y, e.getZ() - cz));
                    }
                    return b.toString();
                });
                long t = Long.parseLong(line.substring(2, line.indexOf(' ')));
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
                if (now < last[0] - 0.01f) {
                    if (line.contains("src=fireball")) fireballs[0]++;
                    else burns[0]++;
                    hitAt.append(' ').append(t).append(line.contains("src=fireball") ? "f" : "b").append('/').append(phase[0]);
                    System.out.println("[blaze-bow] HIT " + phase[0] + " " + line);
                }
                last[0] = now;
                lowest[0] = Math.min(lowest[0], now);
                if (t % 5 == 0 || line.contains(" ball ")) System.out.println("[blaze-bow] " + phase[0] + " " + line);
            };
            int actions = 0;
            // The first choice comes a second in, as in the arena.
            for (int i = 0; i < 20; i++) { context.waitTicks(1); sample.run(); }
            while (!(goneOnServer(server, ids[0]) && goneOnServer(server, ids[1]))
                && server.computeOnServer(s -> s.overworld().getGameTime()) - begun < 1800) {
                String id = goneOnServer(server, ids[0]) ? ids[1] : ids[0];
                JsonObject shoot = new JsonObject();
                shoot.addProperty("target_id", id);
                shoot.addProperty("weapon", "bow");
                shoot.addProperty("max_range", 32);
                phase[0] = "ranged";
                String work = body.startCommand("rangedAttack", shoot, 600);
                body.terminal(work, 600, sample);
                actions++;
                phase[0] = "idle";
                for (int i = 0; i < 30; i++) { context.waitTicks(1); sample.run(); }
            }
            boolean gone = goneOnServer(server, ids[0]) && goneOnServer(server, ids[1]);
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            String said = "gone=" + gone + " fireballs=" + fireballs[0] + " other_hurts=" + burns[0] + " at" + hitAt
                + " lowest=" + lowest[0] + " ticks=" + took + " actions=" + actions;
            check(gone, "two blazes shot with a bow: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:blaze]");
            server.runCommand("kill @e[type=minecraft:small_fireball]");
            server.runCommand("clear @p minecraft:arrow");
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:air");
            server.runCommand("effect clear @p");
        }
    }


    /**
     * One creeper coming at the Body over open ground, an iron sword and no
     * shield: how long the kill takes, and where the creeper was each time it
     * began to swell. A player meets it at the edge of the blow's reach each
     * time it comes back, so it never swells and dies in four blows.
     */
    private static String fightUnitCreeperOne(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        BlockPos start = new BlockPos(cx, Y, cz);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        String[][] armour = {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
            {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}};
        for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:" + piece[1]);
        server.runCommand(fill(cx - 13, Y - 1, cz - 13, cx + 13, Y - 1, cz + 13, "stone"));
        try {
            standAt(context, server, start);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.MOB_GRIEFING, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            server.runCommand("summon minecraft:creeper " + (cx + 10) + ".5 " + Y + " " + cz + ".5 {PersistenceRequired:1b}");
            String id = waitForKind(context, "creeper");
            java.util.function.IntSupplier killedByBody = () -> server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0)
                .getStats().getValue(net.minecraft.stats.Stats.ENTITY_KILLED.get(net.minecraft.world.entity.EntityType.CREEPER)));
            int killedBefore = killedByBody.getAsInt();
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            int[] hits = {0};
            float[] last = {20.0f}, swellWas = {0.0f};
            StringBuilder swells = new StringBuilder();
            Runnable sample = () -> {
                String line = server.computeOnServer(s -> {
                    var p = s.getPlayerList().getPlayers().get(0);
                    var c = s.overworld().getEntity(java.util.UUID.fromString(id));
                    long t = s.overworld().getGameTime() - begun;
                    if (!(c instanceof net.minecraft.world.entity.monster.Creeper creeper) || !creeper.isAlive())
                        return "t=" + t + String.format(java.util.Locale.ROOT, " h%.2f gone", p.getHealth());
                    return "t=" + t + String.format(java.util.Locale.ROOT, " h%.2f d%.2f hp%.0f sw%.2f air=%s",
                        p.getHealth(), creeper.distanceTo(p), creeper.getHealth(), creeper.getSwelling(1.0f), !p.onGround());
                });
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
                if (now < last[0] - 0.01f) {
                    hits[0]++;
                    System.out.println("[creeper-one] HIT " + line);
                }
                last[0] = now;
                int at = line.indexOf(" sw");
                float sw = at < 0 ? 0.0f : Float.parseFloat(line.substring(at + 3, line.indexOf(' ', at + 3)));
                if (sw > 0.0f && swellWas[0] <= 0.0f) {
                    int d = line.indexOf(" d");
                    swells.append(' ').append(line, 2, line.indexOf(' ')).append('@').append(line, d + 2, line.indexOf(' ', d + 2));
                }
                swellWas[0] = sw;
                System.out.println("[creeper-one] " + line);
            };
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            JsonObject terminal = body.terminal(body.startCommand("engageEntity", fight, 900), 900, sample);
            int killed = killedByBody.getAsInt() - killedBefore;
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            JsonObject data = terminal.has("data") && terminal.get("data").isJsonObject() ? terminal.getAsJsonObject("data") : terminal;
            String said = "killed=" + killed + " hits_taken=" + hits[0] + " ticks=" + took + " swells_at=" + (swells.length() == 0 ? " none" : swells)
                + " attacks=" + (data.has("attacks") ? data.get("attacks").getAsString() : "?")
                + " falling_blows=" + (data.has("falling_blows") ? data.get("falling_blows").getAsString() : "0")
                + " steps=" + (data.has("step_ticks") ? data.get("step_ticks").toString() : "?");
            check(killed == 1 && hits[0] == 0, "one creeper: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:creeper]");
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:air");
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.MOB_GRIEFING, true, s));
        }
    }


    /**
     * A skeleton with a bow nine blocks off over open ground at night, an
     * iron sword and no shield. It backs off and shoots as the Body comes; a
     * player runs straight at it and keeps it in reach. Reports the arrows
     * that struck and the ticks to the kill.
     */
    private static String fightUnitArcherRunIn(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        BlockPos start = new BlockPos(cx, Y, cz);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        String[][] armour = {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
            {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}};
        for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:" + piece[1]);
        // Room behind the archer: a skeleton backs away from the Body, and on a
        // floor ending four blocks behind it the last blows knocked it over the
        // edge at two hearts, out of the fight.
        server.runCommand(fill(cx - 13, Y - 1, cz - 21, cx + 33, Y - 1, cz + 21, "stone"));
        try {
            standAt(context, server, start);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            server.runCommand("summon minecraft:skeleton " + (cx + 9) + ".5 " + Y + " " + cz
                + ".5 {PersistenceRequired:1b,equipment:{mainhand:{id:\"minecraft:bow\",count:1}}}");
            String id = waitForKind(context, "skeleton");
            java.util.function.IntSupplier killedByBody = () -> server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0)
                .getStats().getValue(net.minecraft.stats.Stats.ENTITY_KILLED.get(net.minecraft.world.entity.EntityType.SKELETON)));
            int killedBefore = killedByBody.getAsInt();
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            int[] hits = {0};
            float[] last = {20.0f};
            StringBuilder hitAt = new StringBuilder();
            Runnable sample = () -> {
                String line = server.computeOnServer(s -> {
                    var p = s.getPlayerList().getPlayers().get(0);
                    var k = s.overworld().getEntity(java.util.UUID.fromString(id));
                    long t = s.overworld().getGameTime() - begun;
                    String mob = k instanceof net.minecraft.world.entity.LivingEntity l && l.isAlive()
                        ? String.format(java.util.Locale.ROOT, " d%.2f hp%.0f y%.1f", l.distanceTo(p), l.getHealth(), l.getY() - Y) : " gone";
                    return "t=" + t + String.format(java.util.Locale.ROOT, " h%.2f sprint=%s", p.getHealth(), p.isSprinting()) + mob;
                });
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
                if (now < last[0] - 0.01f) {
                    hits[0]++;
                    hitAt.append(' ').append(line, 2, line.indexOf(' '));
                    System.out.println("[archer-run-in] HIT " + line);
                }
                last[0] = now;
                if (line.contains(" t=") || line.startsWith("t=") && Long.parseLong(line.substring(2, line.indexOf(' '))) % 5 == 0)
                    System.out.println("[archer-run-in] " + line);
            };
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            JsonObject terminal = body.terminal(body.startCommand("engageEntity", fight, 900), 900, sample);
            int killed = killedByBody.getAsInt() - killedBefore;
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            JsonObject data = terminal.has("data") && terminal.get("data").isJsonObject() ? terminal.getAsJsonObject("data") : terminal;
            String said = "killed=" + killed + " arrows_struck=" + hits[0] + " at" + hitAt + " ticks=" + took
                + " attacks=" + (data.has("attacks") ? data.get("attacks").getAsString() : "?")
                + " steps=" + (data.has("step_ticks") ? data.get("step_ticks").toString() : "?");
            check(killed == 1, "archer: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:skeleton]");
            server.runCommand("kill @e[type=minecraft:arrow]");
            server.runCommand(fill(cx + 14, Y - 1, cz - 21, cx + 33, Y - 1, cz + 21, "air"));
            server.runCommand(fill(cx - 13, Y - 1, cz - 21, cx + 13, Y - 1, cz - 14, "air"));
            server.runCommand(fill(cx - 13, Y - 1, cz + 14, cx + 13, Y - 1, cz + 21, "air"));
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:air");
        }
    }

    /**
     * A skeleton nine blocks off on open ground, the Body with an iron sword,
     * iron armour and a shield: it closes in between the skeleton's shots and
     * kills it. The shield held up toward an archer while it was out of reach
     * kept the Body where it stood.
     */
    private static String fightUnitArcherShield(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        server.runCommand(fill(cx - 13, Y - 1, cz - 21, cx + 33, Y - 1, cz + 21, "stone"));
        try {
            return shieldedArcherFight(context, server, body, "archer-shield", new BlockPos(cx, Y, cz),
                (cx + 9) + ".5 " + Y + " " + cz + ".5");
        } finally {
            server.runCommand(fill(cx + 14, Y - 1, cz - 21, cx + 33, Y - 1, cz + 21, "air"));
            server.runCommand(fill(cx - 13, Y - 1, cz - 21, cx + 13, Y - 1, cz - 14, "air"));
            server.runCommand(fill(cx - 13, Y - 1, cz + 14, cx + 13, Y - 1, cz + 21, "air"));
        }
    }

    /**
     * A blaze six blocks off in a fortress-height corridor, the Body with iron
     * armour, an iron sword and a shield: blocks while the blaze is lit, then
     * drops the shield during its unlit cooldown to close in and kill it.
     */
    private static String fightUnitBlazeShield(ClientGameTestContext context, TestServerContext server, BodyIpc body, boolean crossfire) {
        int cx = X + 3, cz = FB_Z;
        server.runCommand(fill(cx - 8, Y - 1, cz - 8, cx + 14, Y + 4, cz + 8, "stone"));
        server.runCommand(fill(cx - 7, Y, cz - 7, cx + 13, Y + 3, cz + 7, "air"));
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:shield");
        String[][] armour = {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
            {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}};
        for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:" + piece[1]);
        try {
            standAt(context, server, new BlockPos(cx, Y, cz));
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            server.runCommand("summon minecraft:blaze " + (cx + 6) + ".5 " + Y + " " + cz + ".5 {PersistenceRequired:1b}");
            String id = waitForKind(context, "blaze");
            if (crossfire) {
                // The other shooters stay live while the Body pursues one named target.
                for (int side : new int[]{-5, -2, 2, 5})
                    server.runCommand("summon minecraft:blaze " + (cx + 10) + ".5 " + Y + " " + (cz + side) + ".5 {PersistenceRequired:1b}");
            }
            java.util.function.IntSupplier killedByBody = () -> server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0)
                .getStats().getValue(net.minecraft.stats.Stats.ENTITY_KILLED.get(net.minecraft.world.entity.EntityType.BLAZE)));
            int killedBefore = killedByBody.getAsInt();
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            if (crossfire) {
                fight.addProperty("focus_target", true);
                fight.addProperty("sweep", false);
            }
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            JsonObject terminal = body.terminal(body.startCommand("engageEntity", fight, 600), 600, () -> {});
            int killed = killedByBody.getAsInt() - killedBefore;
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            JsonObject data = terminal.has("data") && terminal.get("data").isJsonObject() ? terminal.getAsJsonObject("data") : terminal;
            int attacks = data.has("attacks") ? data.get("attacks").getAsInt() : 0;
            String said = "killed=" + killed + " ticks=" + took
                + " reason=" + (data.has("reason") ? data.get("reason").getAsString() : "?")
                + " attacks=" + attacks
                + " lost=" + (data.has("body_health_lost") ? data.get("body_health_lost").getAsString() : "?")
                + " steps=" + (data.has("step_ticks") ? data.get("step_ticks").toString() : "?");
            System.out.println("[blaze-shield] " + said);
            check(killed == 1 && attacks >= 3 && goneOnServer(server, id), "blaze-shield: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:blaze]");
            server.runCommand("kill @e[type=minecraft:small_fireball]");
            server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:air");
            server.runCommand(fill(cx - 8, Y, cz - 8, cx + 14, Y + 4, cz + 8, "air"));
            server.runCommand("effect clear @p");
        }
    }

    /**
     * A skeleton at the bottom of a pit three blocks deep, six blocks off,
     * shooting up at the Body, which has a sword and a shield: the Body goes
     * down to it and kills it. Held up toward it while it was out of reach,
     * the shield kept the Body at the rim fight after fight until its arrows
     * killed it.
     */
    private static String fightUnitArcherInPit(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        server.runCommand(fill(cx - 13, Y - 1, cz - 13, cx + 13, Y - 1, cz + 13, "stone"));
        server.runCommand(fill(cx + 1, Y - 4, cz - 3, cx + 7, Y - 1, cz + 3, "stone"));
        server.runCommand(fill(cx + 2, Y - 3, cz - 2, cx + 6, Y - 1, cz + 2, "air"));
        try {
            return shieldedArcherFight(context, server, body, "archer-pit", new BlockPos(cx, Y, cz),
                (cx + 6) + ".5 " + (Y - 3) + " " + cz + ".5");
        } finally {
            server.runCommand(fill(cx + 1, Y - 4, cz - 3, cx + 7, Y - 2, cz + 3, "air"));
            server.runCommand(fill(cx + 1, Y - 1, cz - 3, cx + 7, Y - 1, cz + 3, "stone"));
        }
    }

    /**
     * Which creatures see the Body at a point, read from the client: from the
     * bottom of a pit three blocks deep, a skeleton sees the rim and not a
     * point six blocks back from it, the pit's wall in the way. Points past
     * the read's limit and an id the client does not hold are said as not
     * checked.
     */
    private static String fightUnitSightLines(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        server.runCommand(fill(cx - 13, Y - 1, cz - 13, cx + 13, Y - 1, cz + 13, "stone"));
        server.runCommand(fill(cx + 1, Y - 4, cz - 3, cx + 7, Y - 1, cz + 3, "stone"));
        server.runCommand(fill(cx + 2, Y - 3, cz - 2, cx + 6, Y - 1, cz + 2, "air"));
        try {
            standAt(context, server, new BlockPos(cx - 8, Y, cz));
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            server.runCommand("summon minecraft:skeleton " + (cx + 6) + ".5 " + (Y - 3) + " " + cz + ".5 {NoAI:1b,PersistenceRequired:1b}");
            String id = waitForKind(context, "skeleton");
            String absent = "00000000-0000-4000-8000-000000000000";
            JsonArray points = new JsonArray();
            for (int i = 0; i < 33; i++) {
                JsonArray at = new JsonArray();
                at.add(i == 1 ? cx - 5.5 : cx + 0.5);
                at.add((double) Y);
                at.add(cz + 0.5);
                points.add(at);
            }
            JsonArray ids = new JsonArray();
            ids.add(id);
            ids.add(absent);
            JsonObject params = new JsonObject();
            params.add("points", points);
            params.add("entities", ids);
            JsonObject reply = body.worldRead("sightLines", params);
            JsonObject data = reply.has("data") && reply.get("data").isJsonObject() ? reply.getAsJsonObject("data") : reply;
            System.out.println("[sight-lines] " + data);
            JsonArray read = data.getAsJsonArray("points");
            JsonObject rim = read.get(0).getAsJsonObject(), back = read.get(1).getAsJsonObject(), over = read.get(32).getAsJsonObject();
            check(rim.get("checked").getAsBoolean() && rim.getAsJsonArray("seen_by").toString().contains(id),
                "sight-lines: the skeleton sees the rim: " + rim);
            check(back.get("checked").getAsBoolean() && back.getAsJsonArray("hidden_from").toString().contains(id),
                "sight-lines: the wall hides the point back from the rim: " + back);
            check(!over.get("checked").getAsBoolean() && "over_limit".equals(over.get("reason").getAsString()),
                "sight-lines: the 33rd point is said as not checked: " + over);
            check(data.getAsJsonArray("not_checked").toString().contains(absent)
                && data.getAsJsonArray("not_checked").toString().contains("not_found"),
                "sight-lines: the absent id is said as not found: " + data.get("not_checked"));
            return "rim=" + rim.get("seen_by") + " back=" + back.get("hidden_from") + " not_checked=" + data.get("not_checked");
        } finally {
            server.runCommand("kill @e[type=minecraft:skeleton]");
            server.runCommand(fill(cx + 1, Y - 4, cz - 3, cx + 7, Y - 2, cz + 3, "air"));
            server.runCommand(fill(cx + 1, Y - 1, cz - 3, cx + 7, Y - 1, cz + 3, "stone"));
        }
    }

    /** The Body, with sword, iron armour and shield, fights one skeleton with a bow summoned at the given place. */
    private static String shieldedArcherFight(ClientGameTestContext context, TestServerContext server, BodyIpc body,
                                              String tag, BlockPos start, String skeletonAt) {
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:shield");
        String[][] armour = {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
            {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}};
        for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:" + piece[1]);
        try {
            standAt(context, server, start);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            server.runCommand("summon minecraft:skeleton " + skeletonAt
                + " {PersistenceRequired:1b,equipment:{mainhand:{id:\"minecraft:bow\",count:1}}}");
            String id = waitForKind(context, "skeleton");
            java.util.function.IntSupplier killedByBody = () -> server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0)
                .getStats().getValue(net.minecraft.stats.Stats.ENTITY_KILLED.get(net.minecraft.world.entity.EntityType.SKELETON)));
            int killedBefore = killedByBody.getAsInt();
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            int[] hits = {0};
            float[] last = {20.0f};
            Runnable sample = () -> {
                String line = server.computeOnServer(s -> {
                    var p = s.getPlayerList().getPlayers().get(0);
                    var k = s.overworld().getEntity(java.util.UUID.fromString(id));
                    long t = s.overworld().getGameTime() - begun;
                    String mob = k instanceof net.minecraft.world.entity.LivingEntity l && l.isAlive()
                        ? String.format(java.util.Locale.ROOT, " d%.2f hp%.0f", l.distanceTo(p), l.getHealth()) : " gone";
                    return "t=" + t + String.format(java.util.Locale.ROOT, " h%.2f y%.1f blocking=%s", p.getHealth(), p.getY() - Y, p.isBlocking()) + mob;
                });
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
                if (now < last[0] - 0.01f) {
                    hits[0]++;
                    System.out.println("[" + tag + "] HIT " + line);
                }
                last[0] = now;
                if (Long.parseLong(line.substring(2, line.indexOf(' '))) % 10 == 0) System.out.println("[" + tag + "] " + line);
            };
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            JsonObject terminal = body.terminal(body.startCommand("engageEntity", fight, 900), 900, sample);
            int killed = killedByBody.getAsInt() - killedBefore;
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            JsonObject data = terminal.has("data") && terminal.get("data").isJsonObject() ? terminal.getAsJsonObject("data") : terminal;
            String said = "killed=" + killed + " hits_taken=" + hits[0] + " ticks=" + took
                + " reason=" + (data.has("reason") ? data.get("reason").getAsString() : "?")
                + " attacks=" + (data.has("attacks") ? data.get("attacks").getAsString() : "?")
                + " steps=" + (data.has("step_ticks") ? data.get("step_ticks").toString() : "?");
            check(killed == 1, tag + ": " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:skeleton]");
            server.runCommand("kill @e[type=minecraft:arrow]");
            server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:air");
        }
    }

    /**
     * A cow hurt and fleeing in a fenced pen with steps up to two blocks
     * high, the Body with a wooden sword: it keeps after the cow and kills it.
     * After a hurt cow running over high ground the Body's path finder
     * planned again and again without a step taken, ten seconds long.
     */
    private static String fightUnitCowFleeing(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        server.runCommand("item replace entity @p hotbar.1 with minecraft:wooden_sword");
        server.runCommand(fill(cx - 10, Y - 1, cz - 10, cx + 10, Y - 1, cz + 10, "stone"));
        server.runCommand(fill(cx - 8, Y, cz - 8, cx + 8, Y, cz + 8, "oak_fence"));
        server.runCommand(fill(cx - 7, Y, cz - 7, cx + 7, Y, cz + 7, "air"));
        server.runCommand(fill(cx + 3, Y, cz - 5, cx + 6, Y, cz - 2, "stone"));
        server.runCommand(fill(cx - 6, Y, cz + 2, cx - 2, Y, cz + 5, "stone"));
        server.runCommand(fill(cx - 6, Y + 1, cz + 2, cx - 4, Y + 1, cz + 5, "stone"));
        try {
            standAt(context, server, new BlockPos(cx, Y, cz));
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set noon");
            server.runCommand("summon minecraft:cow " + (cx + 4) + ".5 " + Y + " " + (cz + 3) + ".5 {PersistenceRequired:1b}");
            String id = waitForKind(context, "cow");
            // Hurt by the player, as a cow the Body struck once: it flees.
            server.runCommand("damage @e[type=minecraft:cow,limit=1] 0.5 minecraft:player_attack by @p");
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            int[] plans = {0}, goals = {0};
            boolean[] planning = {false};
            String[] goal = {""};
            Runnable sample = () -> {
                String line = context.computeOnClient(client -> {
                    var finder = baritone.api.BaritoneAPI.getProvider().getPrimaryBaritone();
                    var pathing = finder.getPathingBehavior();
                    boolean now = pathing.getInProgress().isPresent();
                    if (now && !planning[0]) plans[0]++;
                    planning[0] = now;
                    String g = String.valueOf(pathing.getGoal());
                    if (!g.equals(goal[0])) goals[0]++;
                    goal[0] = g;
                    var cow = client.level.getEntities(client.player, client.player.getBoundingBox().inflate(32),
                        e -> e.getUUID().toString().equals(id)).stream().findFirst().orElse(null);
                    return String.format(java.util.Locale.ROOT, "at %.1f %.1f %.1f cow=%s pathing=%s goal=%s",
                        client.player.getX() - cx, client.player.getY() - Y, client.player.getZ() - cz,
                        cow == null ? "-" : String.format(java.util.Locale.ROOT, "%.1f %.1f %.1f ground=%s", cow.getX() - cx, cow.getY() - Y, cow.getZ() - cz, cow.onGround()),
                        pathing.isPathing(), g);
                });
                long t = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
                if (t % 10 == 0) System.out.println("[cow-flee] t=" + t + " plans=" + plans[0] + " goals=" + goals[0] + " " + line);
            };
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("disengage_health", 0);
            JsonObject terminal = body.terminal(body.startCommand("engageEntity", fight, 1200), 1200, sample);
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            JsonObject data = terminal.has("data") && terminal.get("data").isJsonObject() ? terminal.getAsJsonObject("data") : terminal;
            String said = "gone=" + goneOnServer(server, id) + " ticks=" + took + " plans=" + plans[0] + " goals=" + goals[0]
                + " reason=" + (data.has("reason") ? data.get("reason").getAsString() : "?")
                + " attacks=" + (data.has("attacks") ? data.get("attacks").getAsString() : "?")
                + " steps=" + (data.has("step_ticks") ? data.get("step_ticks").toString() : "?");
            check(goneOnServer(server, id) && said.contains("reason=killed"), "cow fleeing: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:cow]");
            context.waitTicks(30);
            server.runCommand(fill(cx - 8, Y, cz - 8, cx + 8, Y + 1, cz + 8, "air"));
        }
    }

    /**
     * Two wither skeletons walking up side by side on open ground, the Body
     * with an iron sword, iron armour and a shield, the kit it carries into
     * a fortress: it kills both, and its health stays at half or more. Each
     * blow of theirs that lands brings wither as well.
     */
    private static String fightUnitTwoWitherSkeletons(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        return twoWitherSkeletons(context, server, body, new int[][] {{7, -1}, {7, 1}});
    }

    /** The same two from both sides, three blocks off: a shield faces one of them. */
    private static String fightUnitTwoWitherSkeletonsFlanked(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        return twoWitherSkeletons(context, server, body, new int[][] {{3, 0}, {-3, 0}});
    }

    private static String twoWitherSkeletons(ClientGameTestContext context, TestServerContext server, BodyIpc body, int[][] at) {
        int cx = X + 3, cz = FB_Z;
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:shield");
        String[][] armour = {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
            {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}};
        for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:" + piece[1]);
        server.runCommand(fill(cx - 13, Y - 1, cz - 13, cx + 13, Y - 1, cz + 13, "stone"));
        try {
            standAt(context, server, new BlockPos(cx, Y, cz));
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            for (int[] off : at)
                server.runCommand("summon minecraft:wither_skeleton " + (cx + off[0]) + ".5 " + Y + " " + (cz + off[1]) + ".5 {PersistenceRequired:1b}");
            String id = waitForKind(context, "wither_skeleton");
            java.util.function.IntSupplier killedByBody = () -> server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0)
                .getStats().getValue(net.minecraft.stats.Stats.ENTITY_KILLED.get(net.minecraft.world.entity.EntityType.WITHER_SKELETON)));
            int killedBefore = killedByBody.getAsInt();
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            int[] hits = {0}, blocked = {0}, withered = {0};
            float[] last = {20.0f}, lowest = {20.0f};
            boolean[] wasBlocking = {false};
            Runnable sample = () -> {
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
                boolean blocking = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).isBlocking());
                boolean wither = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0)
                    .hasEffect(net.minecraft.world.effect.MobEffects.WITHER));
                long t = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
                if (now < last[0] - 1.0f) {
                    hits[0]++;
                    System.out.println("[two-wither] HIT t=" + t + String.format(java.util.Locale.ROOT, " h%.1f blocking=%s", now, blocking));
                }
                if (wither) withered[0]++;
                if (blocking && !wasBlocking[0]) blocked[0]++;
                wasBlocking[0] = blocking;
                last[0] = now;
                lowest[0] = Math.min(lowest[0], now);
            };
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            JsonObject terminal = body.terminal(body.startCommand("engageEntity", fight, 1200), 1200, sample);
            int killed = killedByBody.getAsInt() - killedBefore;
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            JsonObject data = terminal.has("data") && terminal.get("data").isJsonObject() ? terminal.getAsJsonObject("data") : terminal;
            String said = "killed=" + killed + " hits_taken=" + hits[0] + String.format(java.util.Locale.ROOT, " lowest=%.1f", lowest[0])
                + " wither_ticks=" + withered[0] + " shield_raised=" + blocked[0] + " ticks=" + took
                + " reason=" + (data.has("reason") ? data.get("reason").getAsString() : "?")
                + " attacks=" + (data.has("attacks") ? data.get("attacks").getAsString() : "?")
                + " steps=" + (data.has("step_ticks") ? data.get("step_ticks").toString() : "?");
            check(killed == 2 && lowest[0] >= 10.0f, "two wither skeletons: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:wither_skeleton]");
            server.runCommand("kill @e[type=minecraft:item]");
            server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:air");
            server.runCommand("effect clear @p");
        }
    }

    /**
     * A 1x1 falling lava column sits just beside the straight line to a wither
     * skeleton on a flat floor: the Body's sprint-in check accounts for its
     * horizontal hitbox so it does not graze the column, and it finishes the
     * fight cleanly.
     */
    private static String fightUnitLavaColumn(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        int lx = cx + 2, lz = cz - 1;
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:shield");
        String[][] armour = {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
            {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}};
        for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:" + piece[1]);
        server.runCommand(fill(cx - 8, Y - 2, cz - 8, cx + 10, Y - 1, cz + 8, "stone"));
        server.runCommand(fill(cx - 8, Y, cz - 8, cx + 10, Y + 6, cz + 8, "air"));
        try {
            // 1x1 falling lava column right beside the direct approach line.
            server.runCommand(fill(lx, Y - 1, lz, lx, Y - 1, lz, "air"));
            server.runCommand(fill(lx - 1, Y + 5, lz - 1, lx + 1, Y + 5, lz + 1, "stone"));
            server.runCommand(fill(lx, Y + 5, lz, lx, Y + 5, lz, "lava"));
            context.waitFor(client -> !client.level.getFluidState(new BlockPos(lx, Y, lz)).isEmpty(), 300);
            server.runCommand("tp @p " + cx + ".5 " + Y + " " + cz + ".15");
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            server.runCommand("summon minecraft:wither_skeleton " + (cx + 5) + ".5 " + Y + " " + (cz - 1) + ".5 {PersistenceRequired:1b}");
            String id = waitForKind(context, "wither_skeleton");
            java.util.function.IntSupplier killedByBody = () -> server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0)
                .getStats().getValue(net.minecraft.stats.Stats.ENTITY_KILLED.get(net.minecraft.world.entity.EntityType.WITHER_SKELETON)));
            int killedBefore = killedByBody.getAsInt();
            int[] lavaTicks = {0};
            float[] lowest = {20.0f};
            Runnable sample = () -> {
                if (context.computeOnClient(client -> client.player.isInLava())) lavaTicks[0]++;
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
                if (now < lowest[0]) lowest[0] = now;
            };
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            JsonObject terminal = body.terminal(body.startCommand("engageEntity", fight, 1200), 1200, sample);
            int killed = killedByBody.getAsInt() - killedBefore;
            JsonObject data = terminal.has("data") && terminal.get("data").isJsonObject() ? terminal.getAsJsonObject("data") : terminal;
            String said = "killed=" + killed + " lava_ticks=" + lavaTicks[0]
                + String.format(java.util.Locale.ROOT, " lowest=%.1f", lowest[0])
                + " reason=" + (data.has("reason") ? data.get("reason").getAsString() : "?");
            check(killed == 1 && lavaTicks[0] == 0 && lowest[0] >= 10.0f, "fight beside lava column: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:wither_skeleton]");
            server.runCommand("kill @e[type=minecraft:item]");
            server.runCommand(fill(lx - 1, Y - 1, lz - 1, lx + 1, Y + 6, lz + 1, "air"));
            server.runCommand(fill(cx - 8, Y - 1, cz - 8, cx + 10, Y - 1, cz + 8, "stone"));
            server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:air");
            server.runCommand("effect clear @p");
        }
    }

    /**
     * A fight named for a still zombie twelve blocks off, another still one
     * two blocks off on the other side: the near one is struck first, being
     * in reach, and once it is dead the fight goes back for the named one
     * and kills it. Ended at the near one's death, the fight said killed
     * with the named one alive.
     */
    private static String fightUnitBackToNamed(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        server.runCommand(fill(start.getX() - 4, Y, start.getZ() - 3, start.getX() + 14, Y + 3, start.getZ() + 3, "air"));
        server.runCommand(fill(start.getX() - 4, Y - 1, start.getZ() - 3, start.getX() + 14, Y - 1, start.getZ() + 3, "stone"));
        try {
            standAt(context, server, start);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            BlockPos far = start.east(12), near = start.west(2);
            server.runCommand("summon minecraft:zombie " + far.getX() + ".5 " + Y + " " + far.getZ() + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b,IsBaby:0b,Tags:[\"named\"]}");
            server.runCommand("summon minecraft:zombie " + near.getX() + ".5 " + Y + " " + near.getZ() + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b,IsBaby:0b,Tags:[\"near\"]}");
            for (String slot : new String[] {"armor.head", "armor.chest", "armor.legs", "armor.feet", "weapon.mainhand"})
                server.runCommand("item replace entity @e[type=minecraft:zombie] " + slot + " with minecraft:air");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
                entity -> entity.getType() == net.minecraft.world.entity.EntityType.ZOMBIE).size() >= 2, 200);
            String named = taggedUuid(server, "named"), other = taggedUuid(server, "near");
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", named);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            JsonObject terminal = body.command("engageEntity", fight, 1200);
            boolean namedGone = goneOnServer(server, named), otherGone = goneOnServer(server, other);
            String said = "named_gone=" + namedGone + " near_gone=" + otherGone + " " + ended(terminal);
            check(namedGone && otherGone, "back to the named zombie: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:zombie]");
        }
    }

    /**
     * A walk of twenty-four blocks east on open ground past one creature
     * standing on the way, each alone: a zombie is walked around as a player
     * does (the walk keeps four blocks or more from it), a cow is not (the
     * walk passes within two), and a dragon hanging over the end of the walk
     * neither turns it aside nor holds it up. A walk that counted no mob went
     * down a fortress corridor into a wither skeleton.
     */
    /**
     * Two iron ores on open ground, the nearer with a creeper beside it, the
     * farther with none: the Body mines the one away from the creeper, the
     * way a player leaves the ore by the mob for the one in the clear. The
     * mine's own path dropped the Body into a cave beside three creepers.
     */
    /**
     * What the game makes each creature able to do, read from the one
     * mechanism table: a zombie's blow lands within two blocks of centre to
     * centre and comes each second; a skeleton with its bow shoots within 15
     * and needs to see; a creeper swells within 3, a full fuse 1.5 s, power
     * 3; a blaze flies and shoots volleys of three; a shulker never moves.
     */
    /**
     * The Body's own blow on a zombie (natural armour 2) with an iron sword:
     * 6 through the armour is 5.9, four blows at 1.6 a second; a sword two
     * uses from breaking strikes twice, then the bare hand (1 through armour 2
     * is 0.94) nine times. At night: a zombie burns by day.
     */
    private static String fightUnitBodyBlow(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X + 4, Y, FB_Z);
        server.runCommand(fill(start.getX() - 8, Y - 1, start.getZ() - 8, start.getX() + 8, Y - 1, start.getZ() + 8, "stone"));
        server.runCommand(fill(start.getX() - 8, Y, start.getZ() - 8, start.getX() + 8, Y + 6, start.getZ() + 8, "air"));
        try {
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("difficulty normal");
            server.runCommand("time set midnight");
            server.runCommand("kill @e[type=!minecraft:player]");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(32),
                e -> e instanceof net.minecraft.world.entity.Mob).isEmpty(), 100);
            standAt(context, server, start);
            server.runCommand("summon minecraft:zombie " + (start.getX() + 4.5) + " " + Y + " " + (start.getZ() + 0.5)
                + " {NoAI:1b,Silent:1b,PersistenceRequired:1b,IsBaby:0b,Health:20f}");
            for (String slot : new String[] {"armor.head", "armor.chest", "armor.legs", "armor.feet"})
                server.runCommand("item replace entity @e[type=minecraft:zombie] " + slot + " with minecraft:air");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(12),
                e -> e instanceof net.minecraft.world.entity.monster.zombie.Zombie).size() >= 1, 200);
            server.runCommand("item replace entity @p weapon.mainhand with minecraft:iron_sword");
            context.waitTicks(10);
            JsonObject fresh = zombieBlow(body);
            server.runCommand("item replace entity @p weapon.mainhand with minecraft:iron_sword[damage=248]");
            context.waitTicks(10);
            JsonObject worn = zombieBlow(body);
            String said = "fresh=" + fresh + " worn=" + worn;
            check(fresh != null && Math.abs(fresh.get("hurt").getAsDouble() - 5.9) < 0.01
                && fresh.get("blows_to_kill").getAsInt() == 4 && Math.abs(fresh.get("kill_s").getAsDouble() - 2.5) < 0.05
                && fresh.get("weapon_blows_left").getAsInt() == 250 && !fresh.has("weapon_breaks_after"), "fresh sword: " + said);
            check(worn != null && worn.get("weapon_blows_left").getAsInt() == 2 && worn.get("weapon_breaks_after").getAsInt() == 2
                && Math.abs(worn.get("bare_hand_hurt").getAsDouble() - 0.94) < 0.01 && worn.get("blows_to_kill").getAsInt() == 11
                && Math.abs(worn.get("kill_s").getAsDouble() - 5.8) < 0.05, "worn sword: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=!minecraft:player]");
            server.runCommand("item replace entity @p weapon.mainhand with minecraft:air");
            server.runCommand("time set day");
        }
    }

    /**
     * Calm creatures say what turns them on the Body: a piglin sees a Body
     * with no gold armour (with a golden helmet, a strike or gold broken
     * near it); a wolf is struck. A wolf struck by the Body attacks: hostile.
     */
    private static String fightUnitTurnsOnBody(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X + 4, Y, FB_Z);
        server.runCommand(fill(start.getX() - 10, Y - 1, start.getZ() - 10, start.getX() + 10, Y - 1, start.getZ() + 10, "stone"));
        server.runCommand(fill(start.getX() - 10, Y, start.getZ() - 10, start.getX() + 10, Y + 6, start.getZ() + 10, "air"));
        try {
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("difficulty normal");
            server.runCommand("time set day");
            server.runCommand("kill @e[type=!minecraft:player]");
            server.runCommand("item replace entity @p armor.head with minecraft:air");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(32),
                e -> e instanceof net.minecraft.world.entity.Mob).isEmpty(), 100);
            standAt(context, server, start);
            server.runCommand("summon minecraft:piglin " + (start.getX() + 5.5) + " " + Y + " " + (start.getZ() + 0.5)
                + " {NoAI:1b,Silent:1b,PersistenceRequired:1b,IsBaby:0b,IsImmuneToZombification:1b}");
            server.runCommand("summon minecraft:wolf " + (start.getX() - 5.5) + " " + Y + " " + (start.getZ() + 0.5)
                + " {Silent:1b,PersistenceRequired:1b}");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
                e -> e instanceof net.minecraft.world.entity.Mob).size() >= 2, 200);
            context.waitTicks(10);
            JsonObject piglin = entityOf(body, "piglin"), wolf = entityOf(body, "wolf");
            server.runCommand("item replace entity @p armor.head with minecraft:golden_helmet");
            context.waitTicks(10);
            JsonObject gilded = entityOf(body, "piglin");
            server.runCommand("damage @e[type=minecraft:wolf,limit=1] 1 minecraft:player_attack by @p");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
                e -> e instanceof net.minecraft.world.entity.animal.wolf.Wolf w && w.isAggressive()).size() >= 1, 100);
            JsonObject angry = entityOf(body, "wolf");
            String said = "piglin=" + piglin + " gilded=" + gilded + " wolf=" + wolf + " angry=" + angry;
            check(piglin != null && !piglin.get("hostile").getAsBoolean() && turnsOn(piglin).contains("no gold"), "piglin: " + said);
            check(gilded != null && turnsOn(gilded).contains("strikes it"), "gilded: " + said);
            check(wolf != null && !wolf.get("hostile").getAsBoolean() && turnsOn(wolf).contains("strikes it"), "wolf: " + said);
            check(angry != null && angry.get("hostile").getAsBoolean() && !angry.has("turns_on_body_when"), "angry wolf: " + said);
            return "piglin: " + piglin.get("turns_on_body_when") + " gilded: " + gilded.get("turns_on_body_when")
                + " wolf: " + wolf.get("turns_on_body_when") + " angry hostile=" + angry.get("hostile");
        } finally {
            server.runCommand("kill @e[type=!minecraft:player]");
            server.runCommand("item replace entity @p armor.head with minecraft:air");
        }
    }

    private static String turnsOn(JsonObject entity) {
        return entity.has("turns_on_body_when") ? entity.get("turns_on_body_when").getAsString() : "";
    }

    private static JsonObject entityOf(BodyIpc body, String type) {
        for (var element : body.state().getAsJsonArray("entities")) {
            JsonObject entity = element.getAsJsonObject();
            if (entity.has("type") && type.equals(entity.get("type").getAsString())) return entity;
        }
        return null;
    }

    private static JsonObject zombieBlow(BodyIpc body) {
        for (var element : body.state().getAsJsonArray("entities")) {
            JsonObject entity = element.getAsJsonObject();
            if (entity.has("type") && "zombie".equals(entity.get("type").getAsString()) && entity.has("body_blow"))
                return entity.getAsJsonObject("body_blow");
        }
        return null;
    }

    private static String fightUnitMechanismFacts(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X + 4, Y, FB_Z);
        server.runCommand(fill(start.getX() - 12, Y - 1, start.getZ() - 12, start.getX() + 12, Y - 1, start.getZ() + 12, "stone"));
        server.runCommand(fill(start.getX() - 12, Y, start.getZ() - 12, start.getX() + 12, Y + 8, start.getZ() + 12, "air"));
        String[][] mobs = {{"zombie", "6", "0"}, {"skeleton", "-6", "0"}, {"creeper", "0", "6"}, {"blaze", "0", "-6"}, {"shulker", "6", "6"}, {"hoglin", "-6", "-6"}};
        try {
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("difficulty normal");
            server.runCommand("kill @e[type=!minecraft:player]");
            standAt(context, server, start);
            for (String[] mob : mobs)
                server.runCommand("summon minecraft:" + mob[0] + " " + (start.getX() + Integer.parseInt(mob[1]) + 0.5) + " " + Y + " "
                    + (start.getZ() + Integer.parseInt(mob[2]) + 0.5) + " {NoAI:1b,Silent:1b,PersistenceRequired:1b,IsImmuneToZombification:1b}");
            server.runCommand("item replace entity @e[type=minecraft:skeleton] weapon.mainhand with minecraft:bow");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(20),
                e -> e instanceof net.minecraft.world.entity.Mob).size() >= mobs.length, 200);
            context.waitTicks(10);
            JsonObject state = body.state();
            java.util.Map<String, JsonObject> by = new java.util.HashMap<>();
            for (var element : state.getAsJsonArray("entities")) {
                JsonObject entity = element.getAsJsonObject();
                if (entity.has("type")) by.put(entity.get("type").getAsString(), entity);
            }
            JsonObject zombie = by.get("zombie"), skeleton = by.get("skeleton"), creeper = by.get("creeper"),
                blaze = by.get("blaze"), shulker = by.get("shulker"), hoglin = by.get("hoglin");
            String said = "zombie=" + zombie + " skeleton=" + skeleton + " creeper=" + creeper + " blaze=" + blaze + " shulker=" + shulker
                + " hoglin=" + hoglin;
            check(zombie != null && Math.abs(zombie.get("strikes_within").getAsDouble() - 2.02) < 0.02
                && zombie.get("strike_every_s").getAsDouble() == 1.0 && !zombie.has("shoots")
                && Math.abs(zombie.get("knocks_back").getAsDouble() - 3.2) < 0.05, "zombie: " + said);
            check(skeleton != null && skeleton.getAsJsonObject("shoots").get("range").getAsDouble() == 15.0
                && skeleton.getAsJsonObject("shoots").get("every_s").getAsDouble() == 2.0
                && skeleton.getAsJsonObject("shoots").get("needs_sight").getAsBoolean() && !skeleton.has("strikes_within"), "skeleton: " + said);
            check(creeper != null && creeper.getAsJsonObject("blast").get("swells_within").getAsDouble() == 3.0
                && creeper.getAsJsonObject("blast").get("fuse_left_s").getAsDouble() == 1.5
                && creeper.getAsJsonObject("blast").get("power").getAsDouble() == 3.0
                && creeper.getAsJsonObject("blast").get("hurts_within").getAsDouble() == 6.0
                && creeper.get("moves_at").getAsDouble() == 2.7 && !creeper.has("strikes_within")
                && Math.abs(creeper.get("knocks_back").getAsDouble() - 10.3) < 0.05, "creeper: " + said);
            check(blaze != null && blaze.has("flies") && blaze.getAsJsonObject("shoots").get("volley").getAsInt() == 3, "blaze: " + said);
            check(shulker != null && shulker.has("shoots") && !shulker.getAsJsonObject("shoots").get("needs_sight").getAsBoolean(), "shulker: " + said);
            // A hoglin throws what it strikes up as well as away: 1.1 across, 0.9 up.
            check(hoglin != null && hoglin.has("knocks_back") && Math.abs(hoglin.get("knocks_back").getAsDouble() - 11.1) < 0.05, "hoglin: " + said);
            return "zombie " + zombie.get("strikes_within") + " knocks " + zombie.get("knocks_back") + " skeleton " + skeleton.get("shoots") + " creeper " + creeper.get("blast")
                + " blaze " + blaze.get("shoots") + " shulker " + shulker.get("shoots") + " hoglin knocks " + hoglin.get("knocks_back");
        } finally {
            server.runCommand("kill @e[type=!minecraft:player]");
        }
    }

    /**
     * A zombie penned in glass two blocks beside the way: it cannot get out,
     * so a player walks straight past it. Priced by where the mobs can be
     * (the exposure walks), the walk goes by it; priced by a sphere round
     * every mob, it went eight blocks wide.
     */
    private static String fightUnitWalkPastPenned(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 8, Y, FB_Z);
        server.runCommand(fill(start.getX() - 3, Y - 1, start.getZ() - 12, start.getX() + 30, Y - 1, start.getZ() + 12, "stone"));
        server.runCommand(fill(start.getX() - 3, Y, start.getZ() - 12, start.getX() + 30, Y + 12, start.getZ() + 12, "air"));
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        int px = start.getX() + 12, pz = start.getZ() + 3;
        try {
            pricePosture(body, true);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set day");
            server.runCommand("difficulty easy");
            server.runCommand("kill @e[type=!minecraft:player]");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(48),
                e -> e instanceof net.minecraft.world.entity.LivingEntity).isEmpty(), 200);
            server.runCommand(fill(px - 1, Y, pz - 1, px + 1, Y + 2, pz + 1, "glass"));
            server.runCommand(fill(px, Y, pz, px, Y + 1, pz, "air"));
            standAt(context, server, start);
            server.runCommand("summon minecraft:zombie " + px + ".5 " + Y + " " + pz + ".5 {Silent:1b,PersistenceRequired:1b,IsBaby:0b}");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(40),
                e -> e instanceof net.minecraft.world.entity.monster.zombie.Zombie).size() >= 1, 200);
            context.waitTicks(20);
            double[] nearest = {Double.MAX_VALUE};
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            String id = body.startObjective("goto:" + (start.getX() + 24) + ":" + Y + ":" + start.getZ(), 1200);
            JsonObject terminal = body.terminal(id, 1240, () -> {
                double d = context.computeOnClient(c -> Math.hypot(c.player.getX() - (px + 0.5), c.player.getZ() - (pz + 0.5)));
                nearest[0] = Math.min(nearest[0], d);
            });
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            String status = terminal.has("status") ? terminal.get("status").getAsString() : "?";
            String said = String.format(java.util.Locale.ROOT, "%s nearest=%.1f ticks=%d", status, nearest[0], took);
            check("completed".equals(status) && nearest[0] <= 4.0 && took <= 110, "walks straight past a penned zombie: " + said);
            return said;
        } finally {
            pricePosture(body, false);
            server.runCommand("kill @e[type=!minecraft:player]");
            server.runCommand(fill(px - 1, Y, pz - 1, px + 1, Y + 2, pz + 1, "air"));
        }
    }

    private static String fightUnitMineAround(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X + 4, Y, FB_Z);
        BlockPos near = start.offset(6, 0, 0), far = start.offset(-11, 0, 0);
        server.runCommand(fill(start.getX() - 16, Y - 1, start.getZ() - 10, start.getX() + 16, Y - 1, start.getZ() + 10, "stone"));
        server.runCommand(fill(start.getX() - 16, Y, start.getZ() - 10, start.getX() + 16, Y + 8, start.getZ() + 10, "air"));
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:stone_pickaxe");
        double cx = near.getX() + 2.5, cz = near.getZ() + 0.5;
        try {
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set day");
            server.runCommand("difficulty easy");
            server.runCommand("kill @e[type=!minecraft:player]");
            server.runCommand("clear @p minecraft:raw_iron");
            pricePosture(body, true);
            for (BlockPos ore : new BlockPos[] {near, far})
                server.runCommand("setblock " + ore.getX() + " " + ore.getY() + " " + ore.getZ() + " minecraft:iron_ore");
            standAt(context, server, start);
            server.runCommand("summon minecraft:creeper " + cx + " " + Y + " " + cz + " {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(40),
                e -> e instanceof net.minecraft.world.entity.monster.Creeper).size() >= 1
                && "iron_ore".equals(BuiltInRegistries.BLOCK.getKey(client.level.getBlockState(far).getBlock()).getPath()), 200);
            double[] nearest = {Double.MAX_VALUE};
            String id = body.startObjective("mine:iron_ore:raw_iron", 1200);
            JsonObject terminal = body.terminal(id, 1240, () -> {
                double d = context.computeOnClient(c -> Math.hypot(c.player.getX() - cx, c.player.getZ() - cz));
                nearest[0] = Math.min(nearest[0], d);
            });
            String status = terminal.has("status") ? terminal.get("status").getAsString() : "?";
            String nearOre = block(server, near), farOre = block(server, far);
            String said = String.format(java.util.Locale.ROOT, "%s near=%s far=%s nearest_creeper=%.1f", status, nearOre, farOre, nearest[0]);
            check("completed".equals(status) && nearOre.contains("iron_ore") && !farOre.contains("iron_ore") && nearest[0] >= 4.0,
                "mines the ore away from the creeper: " + said);
            return said;
        } finally {
            pricePosture(body, false);
            server.runCommand("kill @e[type=!minecraft:player]");
            server.runCommand("item replace entity @p hotbar.0 with minecraft:air");
        }
    }

    /**
     * The hostile-survival Skill's default prices on the Body's posture: a
     * health is worth 4 s of walking, no step through a strike over 2. Null
     * clears them (no cell priced for mobs).
     */
    private static void pricePosture(BodyIpc body, boolean on) {
        JsonObject posture = new JsonObject();
        if (on) {
            posture.addProperty("health_time_price_s", 4);
            posture.addProperty("step_damage_cap", 2);
        } else {
            posture.add("health_time_price_s", com.google.gson.JsonNull.INSTANCE);
            posture.add("step_damage_cap", com.google.gson.JsonNull.INSTANCE);
        }
        body.command("setPosture", posture, 40);
    }

    /**
     * Goes to a point 24 blocks off past a zombie, a cow and a dragon with the
     * Skill's prices on the posture: around the zombie, past the cow. With no
     * price on the posture, straight past the zombie: how far round a mob
     * a walk goes is the Agent's to price, not the Body's.
     */
    private static String fightUnitWalkAround(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 8, Y, FB_Z);
        server.runCommand(fill(start.getX() - 3, Y - 1, start.getZ() - 12, start.getX() + 30, Y - 1, start.getZ() + 12, "stone"));
        server.runCommand(fill(start.getX() - 3, Y, start.getZ() - 12, start.getX() + 30, Y + 12, start.getZ() + 12, "air"));
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        String[][] walks = {
            {"zombie", "12", "0", "0", "{NoAI:1b,Silent:1b,PersistenceRequired:1b,IsBaby:0b}"},
            {"cow", "12", "0", "1", "{NoAI:1b,Silent:1b,PersistenceRequired:1b}"},
            {"ender_dragon", "22", "7", "0", "{NoAI:1b,Silent:1b,PersistenceRequired:1b}"},
            {"zombie", "12", "0", "0", "{NoAI:1b,Silent:1b,PersistenceRequired:1b,IsBaby:0b}", "unpriced"}};
        StringBuilder said = new StringBuilder();
        boolean ok = true;
        try {
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set day");
            server.runCommand("difficulty easy");
            for (String[] walk : walks) {
                server.runCommand("kill @e[type=!minecraft:player]");
                // The last walk's creature gone from the client too: a dying one is still counted by the path finder.
                context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(48),
                    e -> e instanceof net.minecraft.world.entity.LivingEntity).isEmpty(), 200);
                boolean priced = walk.length < 6;
                pricePosture(body, priced);
                standAt(context, server, start);
                double mx = start.getX() + Integer.parseInt(walk[1]) + 0.5, my = Y + Integer.parseInt(walk[2]),
                    mz = start.getZ() + Integer.parseInt(walk[3]) + 0.5;
                server.runCommand("summon minecraft:" + walk[0] + " " + mx + " " + my + " " + mz + " " + walk[4]);
                String kind = walk[0];
                context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(40),
                    e -> BuiltInRegistries.ENTITY_TYPE.getKey(e.getType()).getPath().equals(kind)).size() >= 1, 200);
                double[] nearest = {Double.MAX_VALUE};
                long begun = server.computeOnServer(s -> s.overworld().getGameTime());
                String id = body.startObjective("goto:" + (start.getX() + 24) + ":" + Y + ":" + start.getZ(), 1200);
                JsonObject terminal = body.terminal(id, 1240, () -> {
                    double d = context.computeOnClient(c -> Math.hypot(c.player.getX() - mx, c.player.getZ() - mz));
                    nearest[0] = Math.min(nearest[0], d);
                });
                long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
                String status = terminal.has("status") ? terminal.get("status").getAsString() : "?";
                boolean done = "completed".equals(status);
                boolean right = switch (kind) {
                    case "zombie" -> done && (priced ? nearest[0] >= 4.0 : nearest[0] <= 2.5);
                    case "cow" -> done && nearest[0] <= 2.0;
                    default -> done && took <= 200;
                };
                ok &= right;
                said.append(String.format(java.util.Locale.ROOT, " %s%s:%s nearest=%.1f ticks=%d", priced ? "" : "unpriced ", kind, status, nearest[0], took));
            }
            check(ok, "walks past a zombie, a cow and a dragon:" + said);
            return said.toString().trim();
        } finally {
            pricePosture(body, false);
            server.runCommand("kill @e[type=!minecraft:player]");
        }
    }

    /**
     * Three blazes about twenty blocks off on open ground, in three
     * directions, the Body with a bow, a shield in the off hand and the
     * Agent's guard_shots on, shooting one arrow an action with a second and
     * a half between actions as in the arena: the fireballs that strike it
     * and the burning they bring, until all three die. In a fortress hall
     * the volleys from twenty blocks and more came through during draws.
     */
    private static String fightUnitBlazeVolleyFar(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 2, cz = FB_Z;
        BlockPos start = new BlockPos(cx, Y, cz);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:bow");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:shield");
        server.runCommand("give @p minecraft:arrow 64");
        String[][] armour = {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
            {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}};
        for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:" + piece[1]);
        server.runCommand(fill(cx - 23, Y, cz - 23, cx + 23, Y + 6, cz + 23, "air"));
        server.runCommand(fill(cx - 23, Y - 1, cz - 23, cx + 23, Y - 1, cz + 23, "stone"));
        int[][] at = {{18, 2, 6}, {-17, 2, -8}, {2, 3, 20}};
        try {
            standAt(context, server, start);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            guardShots(body, true);
            for (int i = 0; i < at.length; i++)
                server.runCommand("summon minecraft:blaze " + (cx + at[i][0]) + ".5 " + (Y + at[i][1]) + " " + (cz + at[i][2])
                    + ".5 {PersistenceRequired:1b,Tags:['v" + i + "']}");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(30),
                e -> e.getType() == net.minecraft.world.entity.EntityType.BLAZE).size() >= 3, 200);
            String[] ids = {taggedUuid(server, "v0"), taggedUuid(server, "v1"), taggedUuid(server, "v2")};
            int[] fireballs = {0}, burns = {0};
            float[] last = {20.0f}, lowest = {20.0f};
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            StringBuilder hitAt = new StringBuilder();
            String[] phase = {"idle"};
            Runnable sample = () -> {
                String line = server.computeOnServer(s -> {
                    var p = s.getPlayerList().getPlayers().get(0);
                    long t = s.overworld().getGameTime() - begun;
                    var src = p.getLastDamageSource();
                    StringBuilder b = new StringBuilder("t=" + t + String.format(java.util.Locale.ROOT,
                        " body %.2f,%.2f h%.2f using=%s blocking=%s src=%s", p.getX() - cx, p.getZ() - cz, p.getHealth(),
                        p.isUsingItem(), p.isBlocking(), src == null ? "-" : src.getMsgId()));
                    for (net.minecraft.world.entity.Entity e : s.overworld().getAllEntities()) {
                        if (e.getType() == net.minecraft.world.entity.EntityType.BLAZE && e.isAlive())
                            b.append(String.format(java.util.Locale.ROOT, " blaze %.1f,%.1f,%.1f d%.1f lit=%s", e.getX() - cx,
                                e.getY() - Y, e.getZ() - cz, e.distanceTo(p), e.isOnFire()));
                        if (e.getType() == net.minecraft.world.entity.EntityType.SMALL_FIREBALL)
                            b.append(String.format(java.util.Locale.ROOT, " ball %.1f,%.1f,%.1f", e.getX() - cx, e.getY() - Y, e.getZ() - cz));
                    }
                    return b.toString();
                });
                long t = Long.parseLong(line.substring(2, line.indexOf(' ')));
                line += context.computeOnClient(c -> String.format(java.util.Locale.ROOT, " | hand=%s ticks=%d yaw=%.0f",
                    c.player.isUsingItem() ? c.player.getUsedItemHand() : "-", c.player.getTicksUsingItem(), c.player.getYRot()));
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
                if (now < last[0] - 0.01f) {
                    boolean ball = line.contains("src=fireball");
                    if (ball) fireballs[0]++;
                    else burns[0]++;
                    hitAt.append(' ').append(t).append(ball ? "f" : "b").append('/').append(phase[0]);
                    System.out.println("[blaze-volley] HIT " + phase[0] + " " + line);
                }
                last[0] = now;
                lowest[0] = Math.min(lowest[0], now);
                if (t % 5 == 0 || line.contains(" ball ")) System.out.println("[blaze-volley] " + phase[0] + " " + line);
            };
            int actions = 0;
            for (int i = 0; i < 20; i++) { context.waitTicks(1); sample.run(); }
            while (!(goneOnServer(server, ids[0]) && goneOnServer(server, ids[1]) && goneOnServer(server, ids[2]))
                && server.computeOnServer(s -> s.overworld().getGameTime()) - begun < 2400) {
                JsonObject shoot = new JsonObject();
                shoot.addProperty("target_type", "blaze");
                shoot.addProperty("weapon", "bow");
                shoot.addProperty("max_range", 32);
                phase[0] = "ranged";
                String work = body.startCommand("rangedAttack", shoot, 600);
                body.terminal(work, 600, sample);
                actions++;
                phase[0] = "idle";
                for (int i = 0; i < 30; i++) { context.waitTicks(1); sample.run(); }
            }
            boolean gone = goneOnServer(server, ids[0]) && goneOnServer(server, ids[1]) && goneOnServer(server, ids[2]);
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            String said = "gone=" + gone + " fireballs=" + fireballs[0] + " burns=" + burns[0] + " at" + hitAt
                + String.format(java.util.Locale.ROOT, " lowest=%.1f", lowest[0]) + " ticks=" + took + " actions=" + actions;
            check(gone && fireballs[0] == 0, "three blazes twenty blocks off: " + said);
            return said;
        } finally {
            guardShots(body, false);
            server.runCommand("kill @e[type=minecraft:blaze]");
            server.runCommand("kill @e[type=minecraft:small_fireball]");
            server.runCommand("kill @e[type=minecraft:arrow]");
            server.runCommand("clear @p minecraft:arrow");
            server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:air");
            server.runCommand(fill(cx - 23, Y, cz - 23, cx + 23, Y + 6, cz + 23, "air"));
        }
    }

    /**
     * A zombie standing in a cloud that takes health, the Body nine blocks
     * off with a sword: its walk waits at the cloud's edge till it clears,
     * the fight going on meanwhile, then it kills the zombie. Waiting at the
     * edge read as a stalled walk, and the fight ended out of reach two
     * seconds in.
     */
    private static String fightUnitEngageWaitsAtCloud(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand(fill(cx - 6, Y - 1, cz - 8, cx + 16, Y - 1, cz + 8, "stone"));
        try {
            standAt(context, server, new BlockPos(cx, Y, cz));
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            // Undead: the cloud's harm heals it, so only the Body's blows kill it.
            server.runCommand("summon minecraft:zombie " + (cx + 9) + ".5 " + Y + " " + cz + ".5 {NoAI:1b,PersistenceRequired:1b}");
            String id = waitForKind(context, "zombie");
            server.runCommand("summon minecraft:area_effect_cloud " + (cx + 9) + ".5 " + Y + " " + cz + ".5"
                + " {custom_particle:{type:\"minecraft:dragon_breath\"},Radius:5.0f,Duration:140,WaitTime:0,ReapplicationDelay:20,"
                + "potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
            context.waitTicks(5);
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            float[] least = {20.0f};
            Runnable sample = () -> least[0] = Math.min(least[0], context.computeOnClient(client -> client.player.getHealth()));
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("disengage_health", 0);
            JsonObject terminal = body.terminal(body.startCommand("engageEntity", fight, 600), 600, sample);
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            JsonObject data = terminal.has("data") && terminal.get("data").isJsonObject() ? terminal.getAsJsonObject("data") : terminal;
            String said = "gone=" + goneOnServer(server, id) + " ticks=" + took + " least_health=" + least[0]
                + " reason=" + (data.has("reason") ? data.get("reason").getAsString() : "?")
                + " waited=" + (data.has("hurting_place_wait_s") ? data.get("hurting_place_wait_s").getAsString() : "0");
            check(goneOnServer(server, id) && said.contains("reason=killed"), "engage waits at the cloud: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:zombie]");
            server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
        }
    }

    /**
     * A hurt cow running about on a fenced stone top eight blocks high, with
     * a bump it jumps on, and blocks in the bag: the Body gets up there and
     * kills it, and while the cow is up there the goal stays up there. A
     * hurt cow on high ground nine blocks above the Body moved the goal down
     * to the Body's level and back at every jump, and on at every block it
     * went; the path up was planned again and again without a step taken,
     * until the ten seconds without a block gained ended the fight.
     */
    private static String fightUnitCowFleeingHigh(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        server.runCommand("item replace entity @p hotbar.1 with minecraft:wooden_sword");
        server.runCommand("item replace entity @p hotbar.2 with minecraft:dirt 64");
        server.runCommand(fill(cx - 10, Y - 1, cz - 10, cx + 16, Y - 1, cz + 10, "stone"));
        server.runCommand(fill(cx + 5, Y, cz - 4, cx + 13, Y + 7, cz + 4, "stone"));
        server.runCommand(fill(cx + 5, Y + 8, cz - 4, cx + 13, Y + 8, cz + 4, "oak_fence"));
        server.runCommand(fill(cx + 6, Y + 8, cz - 3, cx + 12, Y + 8, cz + 3, "air"));
        server.runCommand(fill(cx + 8, Y + 8, cz - 1, cx + 10, Y + 8, cz + 1, "stone"));
        try {
            standAt(context, server, new BlockPos(cx, Y, cz));
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set noon");
            server.runCommand("summon minecraft:cow " + (cx + 7) + ".5 " + (Y + 8) + " " + (cz + 2) + ".5 {PersistenceRequired:1b}");
            String id = waitForKind(context, "cow");
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            int[] plans = {0}, goals = {0}, dropped = {0};
            boolean[] planning = {false};
            String[] goal = {""};
            Runnable sample = () -> {
                long t = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
                // Hurt by the player now and then, as a cow the Body struck: it keeps running.
                if (t % 60 == 0) server.runCommand("damage @e[type=minecraft:cow,limit=1] 0.01 minecraft:player_attack by @p");
                String line = context.computeOnClient(client -> {
                    var finder = baritone.api.BaritoneAPI.getProvider().getPrimaryBaritone();
                    var pathing = finder.getPathingBehavior();
                    boolean now = pathing.getInProgress().isPresent();
                    if (now && !planning[0]) plans[0]++;
                    planning[0] = now;
                    String g = String.valueOf(pathing.getGoal());
                    if (!g.equals(goal[0])) goals[0]++;
                    goal[0] = g;
                    var cow = client.level.getEntities(client.player, client.player.getBoundingBox().inflate(32),
                        e -> e.getUUID().toString().equals(id)).stream().findFirst().orElse(null);
                    // The cow up on the top, the goal set down below it: a jump taken for hovering.
                    if (cow != null && cow.getY() >= Y + 8 && pathing.getGoal() instanceof baritone.api.pathing.goals.GoalNear near
                        && near.getGoalPos().getY() < Y + 7) dropped[0]++;
                    return String.format(java.util.Locale.ROOT, "at %.1f %.1f %.1f cow=%s pathing=%s goal=%s",
                        client.player.getX() - cx, client.player.getY() - Y, client.player.getZ() - cz,
                        cow == null ? "-" : String.format(java.util.Locale.ROOT, "%.1f %.1f %.1f ground=%s", cow.getX() - cx, cow.getY() - Y, cow.getZ() - cz, cow.onGround()),
                        pathing.isPathing(), g);
                });
                if (t % 10 == 0) System.out.println("[cow-high] t=" + t + " plans=" + plans[0] + " goals=" + goals[0] + " " + line);
            };
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("disengage_health", 0);
            JsonObject terminal = body.terminal(body.startCommand("engageEntity", fight, 1800), 1800, sample);
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            JsonObject data = terminal.has("data") && terminal.get("data").isJsonObject() ? terminal.getAsJsonObject("data") : terminal;
            String said = "gone=" + goneOnServer(server, id) + " ticks=" + took + " plans=" + plans[0] + " goals=" + goals[0]
                + " goal_down_ticks=" + dropped[0]
                + " reason=" + (data.has("reason") ? data.get("reason").getAsString() : "?")
                + " body_y=" + context.computeOnClient(client -> client.player.getBlockY() - Y);
            check(goneOnServer(server, id) && said.contains("reason=killed"), "cow fleeing high: " + said);
            check(dropped[0] == 0, "cow fleeing high: the goal went down below the cow on the top: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:cow]");
            context.waitTicks(30);
            server.runCommand(fill(cx + 5, Y, cz - 4, cx + 13, Y + 8, cz + 4, "air"));
            server.runCommand("clear @p minecraft:dirt");
        }
    }

    /**
     * A cow on a stone ledge nine blocks high, six blocks off, and blocks in
     * the bag: the Body gets up there, by a stair dug into the ledge, and
     * kills the cow.
     */
    private static String fightUnitCowOnLedge(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        BlockPos start = new BlockPos(cx, Y, cz);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p hotbar.2 with minecraft:dirt 64");
        server.runCommand(fill(cx - 10, Y - 1, cz - 10, cx + 12, Y - 1, cz + 10, "stone"));
        server.runCommand(fill(cx + 5, Y, cz - 2, cx + 9, Y + 8, cz + 2, "stone"));
        try {
            standAt(context, server, start);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set noon");
            // A cow that stands and falls as cows do, slowed so it does not walk
            // off the top: one with no AI never stands on anything, nor falls.
            server.runCommand("summon minecraft:cow " + (cx + 7) + ".5 " + (Y + 9) + " " + cz + ".5 {PersistenceRequired:1b}");
            String id = waitForKind(context, "cow");
            server.runCommand("effect give @e[type=minecraft:cow] minecraft:slowness infinite 255 true");
            context.waitTicks(20);
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("disengage_health", 0);
            // Every fifth tick: where the Body stands and what its path finder is doing.
            Runnable sample = () -> {
                long t = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
                if (t % 5 != 0) return;
                System.out.println("[cow-ledge] " + context.computeOnClient(client -> {
                    var finder = baritone.api.BaritoneAPI.getProvider().getPrimaryBaritone();
                    var pathing = finder.getPathingBehavior();
                    var walking = pathing.getCurrent();
                    return String.format(java.util.Locale.ROOT, "t=%d at %.1f %.1f %.1f ground=%s pathing=%s planning=%s goal=%s custom=%s path=%s held=%s",
                        t, client.player.getX() - cx, client.player.getY() - Y, client.player.getZ() - cz, client.player.onGround(),
                        pathing.isPathing(), pathing.getInProgress().isPresent(), pathing.getGoal(), finder.getCustomGoalProcess().isActive(),
                        walking == null ? "-" : walking.getPosition() + "/" + walking.getPath().length() + "->" + walking.getPath().getDest(),
                        client.player.getMainHandItem().getItem());
                }));
            };
            JsonObject terminal = body.terminal(body.startCommand("engageEntity", fight, 1800), 1800, sample);
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            JsonObject data = terminal.has("data") && terminal.get("data").isJsonObject() ? terminal.getAsJsonObject("data") : terminal;
            String said = "gone=" + goneOnServer(server, id) + " ticks=" + took
                + " reason=" + (data.has("reason") ? data.get("reason").getAsString() : "?")
                + " body_y=" + context.computeOnClient(client -> client.player.getBlockY() - Y);
            // Killed by the Body: a dying cow of an earlier run is "gone" at once.
            check(goneOnServer(server, id) && said.contains("reason=killed"), "cow on a ledge: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:cow]");
            context.waitTicks(30);
            server.runCommand(fill(cx + 5, Y, cz - 2, cx + 9, Y + 8, cz + 2, "air"));
            server.runCommand("clear @p minecraft:dirt");
        }
    }

    /**
     * Three creepers walking up from three sides of open ground, the Body
     * with an iron sword and a shield as in the arena: fights the nearest one
     * after another until none is left, and kills at least two of them (the
     * game's own count of creepers it killed); the rest blew themselves up.
     * In the arena most of them blew up against the shield.
     */
    private static String fightUnitCreeperTrio(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = FB_Z;
        BlockPos start = new BlockPos(cx, Y, cz);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:shield");
        String[][] armour = {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
            {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}};
        for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:" + piece[1]);
        server.runCommand(fill(cx - 13, Y - 1, cz - 13, cx + 13, Y - 1, cz + 13, "stone"));
        try {
            standAt(context, server, start);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.MOB_GRIEFING, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            int[][] from = {{10, 0}, {-9, 6}, {2, -11}};
            for (int i = 0; i < from.length; i++) {
                server.runCommand("summon minecraft:creeper " + (cx + from[i][0]) + ".5 " + Y + " " + (cz + from[i][1])
                    + ".5 {PersistenceRequired:1b,Tags:['c" + i + "']}");
            }
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
                e -> e.getType() == net.minecraft.world.entity.EntityType.CREEPER).size() >= 3, 200);
            java.util.function.IntSupplier killedByBody = () -> server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0)
                .getStats().getValue(net.minecraft.stats.Stats.ENTITY_KILLED.get(net.minecraft.world.entity.EntityType.CREEPER)));
            java.util.function.IntSupplier alive = () -> server.computeOnServer(s -> {
                int n = 0;
                for (net.minecraft.world.entity.Entity e : s.overworld().getAllEntities())
                    if (e.getType() == net.minecraft.world.entity.EntityType.CREEPER && e.isAlive()) n++;
                return n;
            });
            int killedBefore = killedByBody.getAsInt();
            int[] hits = {0};
            float[] last = {20.0f}, lowest = {20.0f};
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            StringBuilder hitAt = new StringBuilder();
            Runnable sample = () -> {
                String line = server.computeOnServer(s -> {
                    var p = s.getPlayerList().getPlayers().get(0);
                    long t = s.overworld().getGameTime() - begun;
                    StringBuilder b = new StringBuilder("t=" + t + String.format(java.util.Locale.ROOT, " body %.2f,%.2f h%.2f blocking=%s",
                        p.getX() - cx, p.getZ() - cz, p.getHealth(), p.isBlocking()));
                    for (net.minecraft.world.entity.Entity e : s.overworld().getAllEntities()) {
                        if (e instanceof net.minecraft.world.entity.monster.Creeper c && c.isAlive())
                            b.append(String.format(java.util.Locale.ROOT, " c %.1f,%.1f d%.2f hp%.0f sw%.2f", c.getX() - cx, c.getZ() - cz,
                                c.distanceTo(p), c.getHealth(), c.getSwelling(1.0f)));
                    }
                    return b.toString();
                });
                long t = Long.parseLong(line.substring(2, line.indexOf(' ')));
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
                if (now < last[0] - 0.01f) {
                    hits[0]++;
                    hitAt.append(' ').append(t);
                    System.out.println("[creeper-trio] HIT " + line);
                }
                last[0] = now;
                lowest[0] = Math.min(lowest[0], now);
                if (t % 5 == 0) System.out.println("[creeper-trio] " + line);
            };
            int actions = 0;
            while (alive.getAsInt() > 0 && server.computeOnServer(s -> s.overworld().getGameTime()) - begun < 1500) {
                String id = server.computeOnServer(s -> {
                    var p = s.getPlayerList().getPlayers().get(0);
                    net.minecraft.world.entity.Entity best = null;
                    for (net.minecraft.world.entity.Entity e : s.overworld().getAllEntities())
                        if (e.getType() == net.minecraft.world.entity.EntityType.CREEPER && e.isAlive()
                            && (best == null || e.distanceTo(p) < best.distanceTo(p))) best = e;
                    return best == null ? "" : best.getUUID().toString();
                });
                if (id.isEmpty()) break;
                JsonObject fight = new JsonObject();
                fight.addProperty("target_id", id);
                fight.addProperty("style", "fight");
                fight.addProperty("disengage_health", 0);
                String work = body.startCommand("engageEntity", fight, 900);
                body.terminal(work, 900, sample);
                actions++;
            }
            int killed = killedByBody.getAsInt() - killedBefore, left = alive.getAsInt();
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            String said = "killed=" + killed + " blew_up=" + (3 - killed - left) + " left=" + left + " hits_taken=" + hits[0]
                + " at" + hitAt + " lowest=" + lowest[0] + " ticks=" + took + " actions=" + actions;
            // Blocked by the shield, most blew up unkilled (one or none of three
            // killed); kept beyond their swell, finished when the next blow kills
            // and outrun rather than blocked, at least two die to the Body.
            check(left == 0 && killed >= 2, "three creepers: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:creeper]");
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:air");
            server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.MOB_GRIEFING, true, s));
        }
    }

    /**
     * A blaze's fireball fired at the Body from ten blocks just as it starts
     * to draw at a zombie: the fireball leaves at a tenth of a block a tick
     * and speeds up. Judged at the pace it left with, it was seen coming half
     * a second before it struck, and a step at the fifth of a pace a drawn
     * bow walks at did not leave its line. The Body is not struck.
     */
    private static String fightUnitFireballWhileDrawing(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:bow");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        server.runCommand("give @p minecraft:arrow 16");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        BlockPos at = start.east(12);
        server.runCommand("summon minecraft:zombie " + at.getX() + ".5 " + Y + " " + at.getZ() + ".5 {NoAI:1b,Silent:1b,Invulnerable:1b,PersistenceRequired:1b}");
        String id = waitForKind(context, "zombie");
        try {
            JsonObject shoot = new JsonObject();
            shoot.addProperty("target_id", id);
            shoot.addProperty("weapon", "bow");
            shoot.addProperty("expected_shots", 3);
            String work = body.startCommand("rangedAttack", shoot, 600);
            boolean[] fired = {false};
            int[] hurt = {0}, burning = {0};
            float[] last = {20.0f};
            double[] firedFrom = {0.0, 0.0};
            JsonObject terminal = body.terminal(work, 600, () -> {
                if (!fired[0]) {
                    int drawn = context.computeOnClient(client -> client.player.isUsingItem() ? client.player.getTicksUsingItem() : -1);
                    if (drawn >= 1) {
                        double[] p = context.computeOnClient(client -> new double[] {client.player.getX(), client.player.getZ()});
                        firedFrom[0] = p[0];
                        firedFrom[1] = p[1];
                        server.runCommand(String.format(java.util.Locale.ROOT,
                            "summon minecraft:small_fireball %.2f %.2f %.2f {Motion:[0.0d,0.0d,0.1d],acceleration_power:0.1d}",
                            p[0], Y + 1.0, p[1] - 10.0));
                        fired[0] = true;
                    }
                }
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
                if (now < last[0] - 0.01f) hurt[0]++;
                last[0] = now;
                if (server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).isOnFire())) burning[0]++;
            });
            double[] end = context.computeOnClient(client -> new double[] {client.player.getX(), client.player.getZ()});
            String said = "fired=" + fired[0] + " hurt=" + hurt[0] + " burning_ticks=" + burning[0]
                + String.format(java.util.Locale.ROOT, " moved=%.2f", Math.hypot(end[0] - firedFrom[0], end[1] - firedFrom[1]))
                + " shots=" + terminal.get("shots") + " " + ended(terminal);
            check(fired[0] && hurt[0] == 0 && burning[0] == 0, "a fireball while drawing: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:zombie]");
            server.runCommand("kill @e[type=minecraft:small_fireball]");
            server.runCommand("clear @p minecraft:arrow");
        }
    }

    /**
     * Four zombies come at night from the corners of a walled room 17 blocks
     * across, the Body in the middle with an iron sword and iron armour: the
     * cave fight of the arena. All four die and the Body takes at most one
     * blow; the blows taken, the time, and every quarter second the places of
     * the Body and the zombies go to the log ([four-zombies]).
     */
    private static String fightUnitFourZombies(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 4, cz = FB_Z;
        BlockPos start = new BlockPos(cx, Y, cz);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        String[][] armour = {{"armor.head", "iron_helmet"}, {"armor.chest", "iron_chestplate"},
            {"armor.legs", "iron_leggings"}, {"armor.feet", "iron_boots"}};
        for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:" + piece[1]);
        server.runCommand(fill(cx - 9, Y, cz - 9, cx + 9, Y + 3, cz + 9, "stone"));
        server.runCommand(fill(cx - 8, Y, cz - 8, cx + 8, Y + 3, cz + 8, "air"));
        try {
            standAt(context, server, start);
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("time set midnight");
            server.runCommand("difficulty easy");
            int[][] corners = {{-6, -6}, {6, -6}, {-6, 6}, {6, 6}};
            for (int i = 0; i < corners.length; i++) {
                server.runCommand("summon minecraft:zombie " + (cx + corners[i][0]) + ".5 " + Y + " " + (cz + corners[i][1])
                    + ".5 {PersistenceRequired:1b,IsBaby:0b,CanPickUpLoot:0b,Tags:['z" + i + "']}");
            }
            server.runCommand("item replace entity @e[type=minecraft:zombie] weapon.mainhand with minecraft:air");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
                e -> e.getType() == net.minecraft.world.entity.EntityType.ZOMBIE).size() >= 4, 200);
            String first = taggedUuid(server, "z0");
            int[] hits = {0};
            float[] last = {20.0f}, lowest = {20.0f};
            long begun = server.computeOnServer(s -> s.overworld().getGameTime());
            long[] seen = {-1};
            StringBuilder hitAt = new StringBuilder();
            Runnable sample = () -> {
                String line = server.computeOnServer(s -> {
                    var p = s.getPlayerList().getPlayers().get(0);
                    long t = s.overworld().getGameTime() - begun;
                    StringBuilder b = new StringBuilder("t=" + t + String.format(java.util.Locale.ROOT, " body %.2f,%.2f h%.1f",
                        p.getX() - cx, p.getZ() - cz, p.getHealth()));
                    for (net.minecraft.world.entity.Entity e : s.overworld().getAllEntities()) {
                        if (e.getType() == net.minecraft.world.entity.EntityType.ZOMBIE && e.isAlive())
                            b.append(String.format(java.util.Locale.ROOT, " z %.2f,%.2f d%.2f", e.getX() - cx, e.getZ() - cz, e.distanceTo(p)));
                    }
                    return b.toString();
                });
                long t = Long.parseLong(line.substring(2, line.indexOf(' ')));
                float now = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
                if (now < last[0] - 0.01f) {
                    hits[0]++;
                    hitAt.append(' ').append(t);
                    System.out.println("[four-zombies] HIT " + line);
                }
                last[0] = now;
                lowest[0] = Math.min(lowest[0], now);
                if (t / 5 != seen[0]) {
                    seen[0] = t / 5;
                    System.out.println("[four-zombies] " + line);
                }
            };
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", first);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            String work = body.startCommand("engageEntity", fight, 1200);
            JsonObject terminal = body.terminal(work, 1200, sample);
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
            int left = server.computeOnServer(s -> {
                int n = 0;
                for (net.minecraft.world.entity.Entity e : s.overworld().getAllEntities())
                    if (e.getType() == net.minecraft.world.entity.EntityType.ZOMBIE && e.isAlive()) n++;
                return n;
            });
            String said = "left=" + left + " hits_taken=" + hits[0] + " at" + hitAt + " lowest=" + lowest[0] + " ticks=" + took
                + " " + ended(terminal) + " steps=" + terminal.get("step_ticks") + " falling_blows=" + terminal.get("falling_blows")
                + " attacks=" + terminal.get("attacks");
            // Stepped from by where each zombie will be when the blow is ready, the
            // Body took one blow in eight fights; stepped from the nearest one as it
            // stood, two or more in four of seven.
            check(left == 0 && hits[0] <= 1, "four zombies from the corners: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=minecraft:zombie]");
            for (String[] piece : armour) server.runCommand("item replace entity @p " + piece[0] + " with minecraft:air");
            server.runCommand(fill(cx - 9, Y, cz - 9, cx + 9, Y + 3, cz + 9, "air"));
        }
    }

    /**
     * What each creature's blow takes, as the Body says it on easy: a warden
     * 16, a zombie with an iron sword 5, a big magma cube 4; a cow, which
     * does not strike, says nothing. A wither skeleton with its sword walks
     * up to strike and says its blow and its pace; a skeleton with a bow
     * keeps its distance and says neither.
     */
    private static String fightUnitBlowFacts(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("difficulty easy");
        server.runCommand("summon minecraft:warden " + (FB_X + 4) + ".5 " + Y + " " + (FB_Z - 2) + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
        server.runCommand("summon minecraft:zombie " + (FB_X + 4) + ".5 " + Y + " " + (FB_Z + 2) + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b,IsBaby:0b,Tags:[\"armed\"]}");
        server.runCommand("summon minecraft:magma_cube " + (FB_X + 1) + ".5 " + Y + " " + (FB_Z + 3) + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b,Size:3}");
        server.runCommand("summon minecraft:cow " + (FB_X - 1) + ".5 " + Y + " " + (FB_Z - 3) + ".5 {NoAI:1b,PersistenceRequired:1b}");
        server.runCommand("summon minecraft:wither_skeleton " + (FB_X + 6) + ".5 " + Y + " " + (FB_Z + 4) + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
        server.runCommand("summon minecraft:skeleton " + (FB_X + 6) + ".5 " + Y + " " + (FB_Z - 4) + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
        context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
            entity -> entity instanceof net.minecraft.world.entity.LivingEntity).size() >= 6, 200);
        server.runCommand("item replace entity @e[type=minecraft:zombie,tag=armed] weapon.mainhand with minecraft:iron_sword");
        server.runCommand("item replace entity @e[type=minecraft:wither_skeleton] weapon.mainhand with minecraft:stone_sword");
        server.runCommand("item replace entity @e[type=minecraft:skeleton] weapon.mainhand with minecraft:bow");
        context.waitTicks(10);
        java.util.Map<String, String> said = new java.util.TreeMap<>();
        java.util.Map<String, String> paces = new java.util.TreeMap<>();
        for (var value : body.state().getAsJsonArray("entities")) {
            JsonObject entity = value.getAsJsonObject();
            String type = entity.has("type") ? entity.get("type").getAsString().replace("minecraft:", "") : "?";
            said.put(type, entity.has("strikes_for") ? entity.get("strikes_for").getAsString() : "none");
            paces.put(type, entity.has("moves_at") ? entity.get("moves_at").getAsString() : "none");
        }
        check("16.0".equals(said.get("warden")) && "5.0".equals(said.get("zombie")) && "4.0".equals(said.get("magma_cube"))
            && "none".equals(said.get("cow")), "blows as said on easy: " + said);
        check(!"none".equals(said.get("wither_skeleton")) && !"none".equals(paces.get("wither_skeleton"))
            && "none".equals(said.get("skeleton")) && "2.7".equals(paces.get("skeleton")),
            "a wither skeleton with a sword strikes and walks up, a skeleton with a bow strikes not but moves: " + said + " paces " + paces);
        return said + " paces " + paces;
    }

    /**
     * A creeper hisses two blocks east of a Body without armour, a zombie a
     * step behind it to the west: the Body gets out of the blast, so a blast,
     * if it comes, takes at most a graze (the build that backed off facing
     * it lost 4.9; once in six runs this one lost 1.2).
     */
    private static String fightUnitBlastRun(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        for (String slot : new String[] {"weapon.offhand", "armor.head", "armor.chest", "armor.legs", "armor.feet"})
            server.runCommand("item replace entity @p " + slot + " with minecraft:air");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.MOB_GRIEFING, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        BlockPos behind = start.west(2), ahead = start.east(2);
        try {
            server.runCommand("summon minecraft:zombie " + behind.getX() + ".5 " + Y + " " + behind.getZ() + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b,IsBaby:0b}");
            server.runCommand("summon minecraft:creeper " + ahead.getX() + ".5 " + Y + " " + ahead.getZ() + ".5 {PersistenceRequired:1b}");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
                entity -> entity instanceof net.minecraft.world.entity.monster.Creeper).size() >= 1, 200);
            for (String slot : new String[] {"armor.head", "armor.chest", "armor.legs", "armor.feet", "weapon.mainhand"})
                server.runCommand("item replace entity @e[type=minecraft:zombie] " + slot + " with minecraft:air");
            String creeper = server.computeOnServer(s -> s.overworld().getEntities(net.minecraft.world.entity.EntityType.CREEPER,
                entity -> true).getFirst().getUUID().toString());
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", creeper);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            float[] lowest = {20.0f};
            double[] low = {Y};
            java.util.ArrayDeque<String> trail = new java.util.ArrayDeque<>();
            String[] fell = {""};
            String work = body.startCommand("engageEntity", fight, 900);
            JsonObject terminal = body.terminal(work, 900, () -> {
                lowest[0] = Math.min(lowest[0], server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth()));
                // Marks: ^ forward, v back, J jump held, S sprinting, P Baritone pathing.
                String at = context.computeOnClient(client -> String.format(java.util.Locale.ROOT, "%.2f,%.2f,%.2f%s%s%s%s%s",
                    client.player.getX(), client.player.getY(), client.player.getZ(),
                    client.options.keyUp.isDown() ? "^" : "", client.options.keyDown.isDown() ? "v" : "",
                    client.options.keyJump.isDown() ? "J" : "", client.player.isSprinting() ? "S" : "",
                    baritone.api.BaritoneAPI.getProvider().getPrimaryBaritone().getPathingBehavior().isPathing() ? "P" : ""));
                double y = Double.parseDouble(at.split(",")[1].replaceAll("[^0-9.\\-]", ""));
                trail.addLast(at);
                if (trail.size() > 24) trail.removeFirst();
                if (y < Y - 0.5 && fell[0].isEmpty()) fell[0] = String.join(" ", trail);
                low[0] = Math.min(low[0], y);
            });
            JsonObject steps = terminal.has("step_ticks") ? terminal.getAsJsonObject("step_ticks") : new JsonObject();
            check(lowest[0] >= 18.0f && low[0] >= Y - 0.5, "out of a creeper's blast, on the floor: lowest_health=" + lowest[0]
                + " lowest_y=" + low[0] + " steps=" + steps + (fell[0].isEmpty() ? "" : " fell after: " + fell[0]) + " " + ended(terminal));
            return "lowest_health=" + lowest[0] + " lowest_y=" + low[0] + " steps=" + steps;
        } finally {
            server.runCommand("kill @e[type=minecraft:creeper]");
            server.runCommand("kill @e[type=minecraft:zombie]");
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.MOB_GRIEFING, true, s));
        }
    }

    /**
     * A mark flies a circle ten blocks round, its middle 24 blocks off and
     * four up, at the dragon's pace: the bow leads it along its turn, and
     * half the arrows land.
     */
    private static String fightUnitCirclingMark(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        server.runCommand("item replace entity @p hotbar.1 with minecraft:bow");
        server.runCommand("give @p minecraft:arrow 32");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        double cx = start.getX() + 24.5, cy = Y + 4.0, cz = start.getZ() + 0.5, radius = 10.0, rate = 0.06;
        double[] angle = {0.0};
        long[] began = {-1L};
        try {
            server.runCommand(String.format(java.util.Locale.ROOT, "summon minecraft:zombie %.2f %.2f %.2f {NoAI:1b,NoGravity:1b,Silent:1b,"
                + "PersistenceRequired:1b,Tags:[\"mark\"],attributes:[{id:\"minecraft:max_health\",base:1000.0}],Health:1000.0f}",
                cx + radius, cy, cz));
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(40),
                entity -> entity.getType() == net.minecraft.world.entity.EntityType.ZOMBIE).size() >= 1, 200);
            String mark = server.computeOnServer(s -> s.overworld().getEntities(net.minecraft.world.entity.EntityType.ZOMBIE,
                entity -> entity.entityTags().contains("mark")).getFirst().getUUID().toString());
            // Placed by the server's clock, so a tick the test misses or
            // repeats does not jerk the mark: it flies as smoothly as the dragon.
            Runnable fly = () -> server.runOnServer(s -> {
                long now = s.overworld().getGameTime();
                if (began[0] < 0) began[0] = now;
                angle[0] = rate * (now - began[0]);
                for (var m : s.overworld().getEntities(net.minecraft.world.entity.EntityType.ZOMBIE, entity -> entity.entityTags().contains("mark")))
                    m.teleportTo(cx + radius * Math.cos(angle[0]), cy, cz + radius * Math.sin(angle[0]));
            });
            for (int tick = 0; tick < 20; tick++) {
                fly.run();
                context.waitTick();
            }
            JsonObject shoot = new JsonObject();
            shoot.addProperty("target_id", mark);
            shoot.addProperty("weapon", "bow");
            shoot.addProperty("expected_shots", 8);
            shoot.addProperty("max_range", 64);
            float[] health = {server.computeOnServer(s -> s.overworld().getEntities(net.minecraft.world.entity.EntityType.ZOMBIE,
                entity -> entity.entityTags().contains("mark")).getFirst().getHealth())};
            int[] hits = {0};
            // Each arrow's closest pass by the mark, on the server: along its
            // circle (ahead +), up, and the miss from its box.
            java.util.Map<Integer, double[]> passes = new java.util.TreeMap<>();
            String work = body.startCommand("rangedAttack", shoot, 1200);
            JsonObject terminal = body.terminal(work, 1200, () -> {
                fly.run();
                server.runOnServer(s -> {
                    var marks = s.overworld().getEntities(net.minecraft.world.entity.EntityType.ZOMBIE, entity -> entity.entityTags().contains("mark"));
                    if (marks.isEmpty()) return;
                    var m = marks.getFirst();
                    double tx = -Math.sin(angle[0]), tz = Math.cos(angle[0]);
                    for (var arrow : s.overworld().getEntities(net.minecraft.world.entity.EntityType.ARROW, entity -> true)) {
                        double miss = Math.sqrt(m.getBoundingBox().distanceToSqr(arrow.position()));
                        double[] best = passes.get(arrow.getId());
                        if (best == null || miss < best[0]) {
                            double rx = arrow.getX() - m.getX(), rz = arrow.getZ() - m.getZ();
                            passes.put(arrow.getId(), new double[] {miss, rx * tx + rz * tz, arrow.getY() - (m.getY() + 1.0),
                                rx * Math.cos(angle[0]) + rz * Math.sin(angle[0])});
                        }
                    }
                });
                float now = server.computeOnServer(s -> s.overworld().getEntities(net.minecraft.world.entity.EntityType.ZOMBIE,
                    entity -> entity.entityTags().contains("mark")).stream().map(z -> z.getHealth()).findFirst().orElse(0.0f));
                if (now < health[0] - 0.01f) hits[0]++;
                health[0] = now;
            });
            int shots = terminal.has("shots") ? terminal.get("shots").getAsInt() : -1;
            StringBuilder seen = new StringBuilder();
            for (double[] pass : passes.values())
                seen.append(String.format(java.util.Locale.ROOT, " [miss %.1f ahead %.1f up %.1f out %.1f]", pass[0], pass[1], pass[2], pass[3]));
            check(shots >= 6 && hits[0] * 2 >= shots, "a mark circling at the dragon's pace: hits=" + hits[0] + " shots=" + shots
                + " health_left=" + health[0] + seen + " " + ended(terminal));
            return "hits=" + hits[0] + " shots=" + shots + " health_left=" + health[0] + seen;
        } finally {
            server.runCommand("kill @e[type=minecraft:arrow]");
            server.runCommand("kill @e[tag=mark]");
        }
    }

    /**
     * A zombie hangs four and a half blocks east over a gap in the floor
     * that begins half a block from the Body, nothing under it: the Body
     * does not rush at it over the edge.
     */
    private static String fightUnitNoRushOverEdge(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        try {
            server.runCommand(fill(start.getX() + 1, Y - 2, start.getZ() - 3, start.getX() + 6, Y - 1, start.getZ() + 3, "air"));
            server.runCommand("summon minecraft:zombie " + (start.getX() + 4) + ".9 " + Y + " " + start.getZ()
                + ".5 {NoAI:1b,NoGravity:1b,Silent:1b,PersistenceRequired:1b,IsBaby:0b,Tags:[\"over\"]}");
            String id = waitForKind(context, "zombie");
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            double[] low = {Y};
            String work = body.startCommand("engageEntity", fight, 300);
            JsonObject terminal = body.terminal(work, 400, () -> low[0] = Math.min(low[0],
                context.computeOnClient(client -> client.player.getY())));
            JsonObject steps = terminal.has("step_ticks") ? terminal.getAsJsonObject("step_ticks") : new JsonObject();
            check(low[0] >= Y - 0.5, "a zombie over a gap: lowest_y=" + low[0] + " steps=" + steps + " " + ended(terminal));
            return "lowest_y=" + low[0] + " steps=" + steps + " " + ended(terminal);
        } finally {
            server.runCommand("kill @e[tag=over]");
            server.runCommand(fill(start.getX() + 1, Y - 2, start.getZ() - 3, start.getX() + 6, Y - 1, start.getZ() + 3, "stone"));
        }
    }

    /**
     * The Body with a sword, a shield and the Agent's guard_shots on: a
     * splash potion thrown at it standing between actions does not bring
     * the shield up, which stops none of a splash; then a witch six blocks
     * off is closed on and killed without raising it. She does not give way
     * to blows, so the fight stays on the floor.
     */
    private static String fightUnitWitchNoGuard(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:shield");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        guardShots(body, true);
        try {
            context.waitTicks(5);
            server.runCommand("summon minecraft:splash_potion " + (start.getX() + 0.5) + " " + (Y + 2.0) + " " + (start.getZ() + 8.5)
                + " {Motion:[0.0d,0.0d,-1.2d],Item:{id:\"minecraft:splash_potion\",count:1,"
                + "components:{\"minecraft:potion_contents\":{potion:\"minecraft:water\"}}}}");
            boolean raised = false;
            for (int tick = 0; tick < 30; tick++) {
                context.waitTicks(1);
                raised |= context.computeOnClient(client -> client.player.isUsingItem());
            }
            check(!raised, "a splash potion thrown at the standing Body brought the shield up");
            server.runCommand("summon minecraft:witch " + (start.getX() + 6) + ".5 " + Y + " " + start.getZ()
                + ".5 {PersistenceRequired:1b,attributes:[{id:\"minecraft:knockback_resistance\",base:1.0}]}");
            String id = waitForKind(context, "witch");
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            JsonObject terminal = body.command("engageEntity", fight, 1200);
            JsonObject steps = terminal.has("step_ticks") ? terminal.getAsJsonObject("step_ticks") : new JsonObject();
            int guarded = (steps.has("guard") ? steps.get("guard").getAsInt() : 0)
                + (steps.has("guard-advance") ? steps.get("guard-advance").getAsInt() : 0)
                + (steps.has("guard-shot") ? steps.get("guard-shot").getAsInt() : 0);
            boolean gone = goneOnServer(server, id);
            float health = server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth());
            check(gone && guarded == 0, "a witch: gone=" + gone + " guarded_ticks=" + guarded + " health=" + health + " steps=" + steps
                + " " + ended(terminal));
            return "gone=" + gone + " health=" + health + " steps=" + steps;
        } finally {
            guardShots(body, false);
            server.runCommand("kill @e[type=minecraft:witch]");
            server.runCommand("effect clear @p");
            server.runCommand("item replace entity @p weapon.offhand with minecraft:air");
        }
    }

    /**
     * A walk whose straight way passes a zombie goes around it rather than by
     * it, with the Skill's prices on the posture. Judged on how near the Body
     * comes to the zombie on the way.
     */
    private static String fightUnitAwayAroundMobs(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        standAt(context, server, start);
        server.runCommand("difficulty easy");
        double zx = start.getX() + 7.5, zz = start.getZ() + 0.5;
        try {
            pricePosture(body, true);
            server.runCommand("summon minecraft:zombie " + zx + " " + Y + " " + zz
                + " {NoAI:1b,Silent:1b,Invulnerable:1b,PersistenceRequired:1b,Tags:[\"away\"]}");
            waitForKind(context, "zombie");
            double[] nearest = {Double.MAX_VALUE};
            String id = body.startObjective("near:" + (start.getX() + 14) + ":" + Y + ":" + start.getZ() + ":1", 400);
            JsonObject terminal = body.terminal(id, 440, () -> {
                double d = context.computeOnClient(client -> Math.hypot(client.player.getX() - zx, client.player.getZ() - zz));
                nearest[0] = Math.min(nearest[0], d);
            });
            check("completed".equals(terminal.get("status").getAsString()) && nearest[0] >= 4.0,
                "a walk away from hostiles past a zombie: nearest " + String.format("%.1f", nearest[0]) + " " + ended(terminal));
            return "nearest=" + String.format("%.1f", nearest[0]);
        } finally {
            pricePosture(body, false);
            server.runCommand("kill @e[tag=away]");
        }
    }

    /**
     * On top of a pillar of its own dirt twenty blocks up, a blaze at the top's
     * level: the run away from it, sent as move_away sends it when no stand on
     * that level is far enough (the ground around the pillar's foot), reaches
     * the ground dug down through the pillar, with no fall that hurts.
     */
    private static String fightUnitAwayDownPillar(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = FB_X - 4, cz = FB_Z;
        server.runCommand(fill(cx - 8, Y - 1, cz - 8, cx + 8, Y - 1, cz + 8, "stone"));
        server.runCommand(fill(cx - 8, Y, cz - 8, cx + 8, Y + 23, cz + 8, "air"));
        server.runCommand(fill(cx, Y, cz, cx, Y + 19, cz, "dirt"));
        try {
            standAt(context, server, new BlockPos(cx, Y + 20, cz));
            server.runCommand("difficulty easy");
            server.runCommand("summon minecraft:blaze " + (cx + 3.5) + " " + (Y + 21) + " " + (cz + 0.5)
                + " {NoAI:1b,Silent:1b,Invulnerable:1b,PersistenceRequired:1b,Tags:[\"away\"]}");
            waitForKind(context, "blaze");
            String goals = "any:near:" + (cx - 4) + ":" + Y + ":" + cz + ":0|near:" + cx + ":" + Y + ":" + (cz + 4)
                + ":0|near:" + cx + ":" + Y + ":" + (cz - 4) + ":0|near:" + (cx - 4) + ":" + Y + ":" + (cz - 4) + ":0";
            return downAndOnGround(context, server, body, goals, "pillar");
        } finally {
            server.runCommand("kill @e[tag=away]");
            server.runCommand(fill(cx, Y, cz, cx, Y + 19, cz, "air"));
        }
    }

    /**
     * At the edge of a stone floor eight blocks up, a zombie on the floor: the
     * run away reaches the ground past the edge dug down, not by a fall.
     */
    private static String fightUnitAwayDownLedge(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = FB_X - 4, cz = FB_Z;
        server.runCommand(fill(cx - 8, Y - 1, cz - 8, cx + 8, Y - 1, cz + 8, "stone"));
        server.runCommand(fill(cx - 8, Y, cz - 8, cx + 8, Y + 12, cz + 8, "air"));
        server.runCommand(fill(cx - 6, Y, cz - 3, cx, Y + 7, cz + 3, "stone"));
        try {
            standAt(context, server, new BlockPos(cx, Y + 8, cz));
            server.runCommand("difficulty easy");
            server.runCommand("summon minecraft:zombie " + (cx - 3.5) + " " + (Y + 8) + " " + (cz + 0.5)
                + " {NoAI:1b,Silent:1b,Invulnerable:1b,PersistenceRequired:1b,Tags:[\"away\"]}");
            waitForKind(context, "zombie");
            String goals = "any:near:" + (cx + 2) + ":" + Y + ":" + cz + ":0|near:" + (cx + 4) + ":" + Y + ":" + cz
                + ":0|near:" + (cx + 2) + ":" + Y + ":" + (cz + 2) + ":0|near:" + (cx + 2) + ":" + Y + ":" + (cz - 2) + ":0";
            return downAndOnGround(context, server, body, goals, "ledge");
        } finally {
            server.runCommand("kill @e[tag=away]");
            server.runCommand(fill(cx - 6, Y, cz - 3, cx, Y + 7, cz + 3, "air"));
        }
    }

    private static String downAndOnGround(ClientGameTestContext context, TestServerContext server, BodyIpc body, String goals, String where) {
        float before = context.computeOnClient(client -> client.player.getHealth());
        float[] lowest = {before};
        long begun = server.computeOnServer(s -> s.overworld().getGameTime());
        pricePosture(body, true);
        JsonObject terminal;
        try {
            String id = body.startObjective(goals, 1200);
            terminal = body.terminal(id, 1240, () -> lowest[0] = Math.min(lowest[0],
                context.computeOnClient(client -> client.player.getHealth())));
        } finally {
            pricePosture(body, false);
        }
        long took = server.computeOnServer(s -> s.overworld().getGameTime()) - begun;
        BlockPos end = feet(context);
        boolean grounded = context.computeOnClient(client -> client.player.onGround());
        check("completed".equals(terminal.get("status").getAsString()) && end.getY() == Y && grounded
                && lowest[0] >= before - 0.01f,
            "down from the " + where + ": end " + end + " lowest " + lowest[0] + " of " + before + " " + ended(terminal));
        return where + " ticks=" + took + " end=" + end.toShortString() + " lowest=" + lowest[0];
    }

    /**
     * From a floor five blocks up, a creature on the ground thirteen blocks
     * off past the floor's edge: every flat arrow strikes the edge. No lob is
     * loosed at it (a creature moves through the seconds a lob flies); the
     * shot is said as blocked, with where a clear one is.
     */
    private static String fightUnitNoLobAtCreature(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = FB_X - 4, cz = FB_Z;
        server.runCommand("item replace entity @p hotbar.1 with minecraft:bow");
        server.runCommand("give @p minecraft:arrow 16");
        server.runCommand(fill(cx - 16, Y - 1, cz - 4, cx + 4, Y - 1, cz + 4, "stone"));
        server.runCommand(fill(cx - 16, Y, cz - 4, cx + 4, Y + 9, cz + 4, "air"));
        server.runCommand(fill(cx - 8, Y, cz - 3, cx + 3, Y + 4, cz + 3, "stone"));
        try {
            standAt(context, server, new BlockPos(cx, Y + 5, cz));
            server.runCommand("difficulty easy");
            server.runCommand("summon minecraft:blaze " + (cx - 12.5) + " " + Y + " " + (cz + 0.5)
                + " {NoAI:1b,Silent:1b,PersistenceRequired:1b,Tags:[\"lob\"]}");
            String id = waitForKind(context, "blaze");
            int arrowsBefore = context.computeOnClient(client -> countItem(client, "arrow"));
            JsonObject shoot = new JsonObject();
            shoot.addProperty("target_id", id);
            shoot.addProperty("weapon", "bow");
            shoot.addProperty("max_range", 32);
            JsonObject terminal = body.command("rangedAttack", shoot, 300);
            int arrowsAfter = context.computeOnClient(client -> countItem(client, "arrow"));
            float pitch = context.computeOnClient(client -> client.player.getXRot());
            String reason = terminal.has("reason") ? terminal.get("reason").getAsString() : "";
            String said = "reason=" + reason + " arrows " + arrowsBefore + "->" + arrowsAfter + " pitch=" + Math.round(pitch)
                + " clear_from=" + terminal.get("clear_shot_from");
            check("no_clear_shot".equals(reason) && arrowsAfter == arrowsBefore && terminal.has("clear_shot_from"),
                "a creature past the floor's edge below: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[tag=lob]");
            server.runCommand("kill @e[type=minecraft:arrow]");
            server.runCommand("clear @p minecraft:arrow");
            server.runCommand(fill(cx - 8, Y, cz - 3, cx + 3, Y + 4, cz + 3, "air"));
        }
    }

    private static void guardShots(BodyIpc body, boolean on) {
        JsonObject setting = new JsonObject();
        setting.addProperty("guard_shots", on);
        body.command("setInstincts", setting, 100);
    }

    /**
     * The Agent's guard_shots on and a shield in the off hand: an arrow flies
     * at the Body standing between actions, and the shield is up when it
     * comes; no harm taken. Off (the default), the Body steps aside instead.
     */
    private static String fightUnitGuardIdle(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p weapon.offhand with minecraft:shield");
        standAt(context, server, start);
        server.runCommand("difficulty easy");
        guardShots(body, true);
        try {
            context.waitTicks(5);
            server.runCommand("summon minecraft:arrow " + (start.getX() + 0.5) + " " + (Y + 1.3) + " " + (start.getZ() + 9.5)
                + " {Motion:[0.0d,0.0d,-1.2d],NoGravity:1b,damage:4.0d,pickup:0b}");
            boolean blocked = false;
            for (int tick = 0; tick < 40; tick++) {
                context.waitTicks(1);
                blocked |= context.computeOnClient(client -> client.player.isBlocking());
            }
            float health = context.computeOnClient(client -> client.player.getHealth());
            boolean lowered = context.computeOnClient(client -> !client.player.isUsingItem());
            check(blocked && health >= 19.5f && lowered, "an arrow at the guarding Body: blocked=" + blocked
                + " health=" + health + " shield_lowered_after=" + lowered);
            return "blocked=" + blocked + " health=" + health;
        } finally {
            guardShots(body, false);
        }
    }

    /**
     * guard_shots on, a shield in the off hand, the Body shooting three
     * arrows at a still zombie while an arrow flies at it: the shield or a
     * step meets the arrow, and the three shots are still loosed.
     */
    private static String fightUnitGuardWhileShooting(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p weapon.offhand with minecraft:shield");
        server.runCommand("item replace entity @p hotbar.1 with minecraft:bow");
        server.runCommand("give @p minecraft:arrow 16");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        BlockPos at = start.east(12);
        server.runCommand("summon minecraft:zombie " + at.getX() + ".5 " + Y + " " + at.getZ() + ".5 {NoAI:1b,Silent:1b,Invulnerable:1b,PersistenceRequired:1b}");
        String id = waitForKind(context, "zombie");
        guardShots(body, true);
        try {
            JsonObject shoot = new JsonObject();
            shoot.addProperty("target_id", id);
            shoot.addProperty("weapon", "bow");
            shoot.addProperty("expected_shots", 3);
            String work = body.startCommand("rangedAttack", shoot, 900);
            context.waitTicks(10);
            server.runCommand("summon minecraft:arrow " + (start.getX() + 0.5) + " " + (Y + 1.3) + " " + (start.getZ() + 9.5)
                + " {Motion:[0.0d,0.0d,-1.2d],NoGravity:1b,damage:4.0d,pickup:0b}");
            JsonObject terminal = body.terminal(work, 900, () -> {});
            int shots = terminal.has("shots") ? terminal.get("shots").getAsInt() : -1;
            check("completed".equals(terminal.get("status").getAsString()) && shots >= 3,
                "shooting with the guard on ended " + ended(terminal) + " shots=" + shots);
            return "shots=" + shots + " " + ended(terminal);
        } finally {
            guardShots(body, false);
        }
    }

    /**
     * A calm enderman (no AI) five blocks off on open ground: a fight with it
     * goes to it and strikes it until it dies. Waiting for a mob that never
     * comes, the Body stood beside it and the fight ended unstruck.
     */
    private static String fightUnitCalmEnderman(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        BlockPos at = start.east(5);
        server.runCommand("summon minecraft:enderman " + at.getX() + ".5 " + Y + " " + at.getZ() + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
        String id = waitForKind(context, "enderman");
        JsonObject fight = new JsonObject();
        fight.addProperty("target_id", id);
        fight.addProperty("style", "fight");
        fight.addProperty("disengage_health", 0);
        JsonObject terminal = body.command("engageEntity", fight, 1200);
        boolean gone = goneOnServer(server, id);
        check(gone, "the fight with a calm enderman ended " + ended(terminal) + " attacks=" + terminal.get("attacks")
            + " enderman_gone=" + gone + " body at " + feet(context));
        return "attacks=" + terminal.get("attacks") + " " + ended(terminal);
    }

    /**
     * A ghast's fireball flies at the Body from eight blocks while it fights
     * a zombie beside it: the Body strikes the fireball, which the game sends
     * back the way the Body looks, and takes no harm.
     */
    private static String fightUnitFireballBack(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("time set midnight");
        server.runCommand("difficulty easy");
        BlockPos at = start.east(2);
        server.runCommand("summon minecraft:zombie " + at.getX() + ".5 " + Y + " " + at.getZ() + ".5 {NoAI:1b,Silent:1b,Invulnerable:1b,PersistenceRequired:1b}");
        String id = waitForKind(context, "zombie");
        JsonObject fight = new JsonObject();
        fight.addProperty("target_id", id);
        fight.addProperty("style", "fight");
        fight.addProperty("disengage_health", 0);
        String work = body.startCommand("engageEntity", fight, 900);
        context.waitTicks(30);
        server.runCommand("summon minecraft:fireball " + (start.getX() + 0.5) + " " + (Y + 1.2) + " " + (start.getZ() + 8.5)
            + " {Motion:[0.0d,0.0d,-0.8d],acceleration_power:0.05d}");
        // Sent back, as the game has it: the fireball now the Body's own, flying off.
        boolean sentBack = false;
        for (int tick = 0; tick < 60 && !sentBack; tick++) {
            context.waitTicks(1);
            sentBack = server.computeOnServer(s -> {
                for (var entity : s.overworld().getAllEntities()) {
                    if (entity instanceof net.minecraft.world.entity.projectile.Projectile shot && entity.isAlive()
                        && entity.getType() == net.minecraft.world.entity.EntityType.FIREBALL
                        && shot.getOwner() instanceof net.minecraft.world.entity.player.Player
                        && entity.getDeltaMovement().z > 0.0) return true;
                }
                return false;
            });
        }
        context.waitTicks(20);
        float health = context.computeOnClient(client -> client.player.getHealth());
        body.cancel(work);
        JsonObject terminal = body.terminal(work, 200, () -> {});
        check(sentBack && health >= 19.5f, "the fireball came at the fighting Body: sent_back=" + sentBack
            + " health=" + health + " " + ended(terminal));
        return "sent_back=" + sentBack + " health=" + health + " shots_sent_back=" + terminal.get("shots_sent_back");
    }

    /**
     * The Body stands idle, bow in hand, at the tip of a causeway over lava:
     * lava on both sides and behind. A fireball flies at it as a ghast's does:
     * the Body comes through unhurt and stays out of the lava (struck back,
     * the fireball flies off; a side-step has no ground to land on).
     */
    private static String fightUnitCausewayFireball(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        int sx = start.getX(), sz = start.getZ();
        standAt(context, server, start);
        server.runCommand("item replace entity @p weapon.mainhand with minecraft:bow");
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("difficulty easy");
        float lowest = 20.0f;
        boolean inLava = false, sentBack = false;
        try {
            server.runCommand(fill(sx - 3, Y - 2, sz - 2, sx + 3, Y - 2, sz + 2, "stone"));
            server.runCommand(fill(sx - 3, Y - 1, sz - 2, sx - 1, Y - 1, sz + 2, "lava"));
            server.runCommand(fill(sx, Y - 1, sz - 2, sx + 3, Y - 1, sz - 1, "lava"));
            server.runCommand(fill(sx, Y - 1, sz + 1, sx + 3, Y - 1, sz + 2, "lava"));
            server.runCommand("tp @p " + (sx + 0.5) + " " + Y + " " + (sz + 0.5) + " -90 0");
            context.waitTicks(10);
            server.runCommand("summon minecraft:fireball " + (sx + 14.5) + " " + (Y + 1.2) + " " + (sz + 0.5)
                + " {Motion:[-0.1d,0.0d,0.0d],acceleration_power:0.1d}");
            for (int tick = 0; tick < 80; tick++) {
                context.waitTicks(1);
                lowest = Math.min(lowest, context.computeOnClient(client -> client.player.getHealth()));
                inLava |= context.computeOnClient(client -> client.player.isInLava());
                sentBack |= server.computeOnServer(s -> {
                    for (var entity : s.overworld().getAllEntities()) {
                        if (entity instanceof net.minecraft.world.entity.projectile.Projectile shot && entity.isAlive()
                            && entity.getType() == net.minecraft.world.entity.EntityType.FIREBALL
                            && shot.getOwner() instanceof net.minecraft.world.entity.player.Player
                            && entity.getDeltaMovement().x > 0.0) return true;
                    }
                    return false;
                });
            }
        } finally {
            server.runCommand("kill @e[type=minecraft:fireball]");
            server.runCommand(fill(sx - 3, Y - 1, sz - 2, sx + 3, Y - 1, sz + 2, "stone"));
            server.runCommand(fill(sx - 3, Y - 2, sz - 2, sx + 3, Y - 2, sz + 2, "air"));
            server.runCommand("fill " + (sx - 4) + " " + Y + " " + (sz - 3) + " " + (sx + 15) + " " + (Y + 1) + " " + (sz + 3)
                + " minecraft:air replace minecraft:fire");
        }
        check(lowest >= 19.5f && !inLava, "a fireball at the Body on a causeway over lava: lowest_health=" + lowest
            + " in_lava=" + inLava + " sent_back=" + sentBack);
        return "lowest_health=" + lowest + " sent_back=" + sentBack;
    }

    /**
     * A fight with the mobs at hand, named on the nearer of two zombies six
     * blocks west, while a witch stands nine blocks east: the Body
     * goes for the witch first, since the zombies come to it anyway and the
     * witch's potions land wherever it steps.
     */
    private static String fightUnitShootersFirst(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        int x = start.getX(), z = start.getZ();
        // A walled pen: the mobs stay on the floor the Body can walk.
        server.runCommand(fill(x - 10, Y - 1, z - 8, x + 13, Y - 1, z + 8, "stone"));
        server.runCommand(fill(x - 10, Y, z - 8, x + 13, Y + 2, z + 8, "stone"));
        server.runCommand(fill(x - 9, Y, z - 7, x + 12, Y + 3, z + 7, "air"));
        server.runCommand("kill @e[type=!minecraft:player]");
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        for (String slot : new String[] {"weapon.offhand", "armor.head", "armor.chest", "armor.legs", "armor.feet"})
            server.runCommand("item replace entity @p " + slot + " with minecraft:air");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("difficulty easy");
        server.runCommand("effect clear @p");
        server.runOnServer(s -> s.getPlayerList().getPlayers().get(0).setHealth(20.0f));
        String calm = "{Silent:1b,PersistenceRequired:1b,CanPickUpLoot:0b,IsBaby:0b}";
        server.runCommand("summon minecraft:zombie " + (x - 6) + ".5 " + Y + " " + (z + 1) + ".5 " + calm);
        server.runCommand("summon minecraft:zombie " + (x - 5) + ".5 " + Y + " " + (z - 4) + ".5 " + calm);
        server.runCommand("summon minecraft:witch " + (x + 9) + ".5 " + Y + " " + z
            + ".5 {PersistenceRequired:1b,CanPickUpLoot:0b,attributes:[{id:\"minecraft:knockback_resistance\",base:1.0}]}");
        context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
            entity -> entity instanceof net.minecraft.world.entity.Mob).size() >= 3, 200);
        java.util.Map<String, String> kinds = server.computeOnServer(s -> {
            java.util.Map<String, String> found = new java.util.LinkedHashMap<>();
            for (var entity : s.overworld().getAllEntities())
                if (entity instanceof net.minecraft.world.entity.Mob)
                    found.put(entity.getUUID().toString(), BuiltInRegistries.ENTITY_TYPE.getKey(entity.getType()).getPath());
            return found;
        });
        String nearest = context.computeOnClient(client -> {
            net.minecraft.world.entity.Entity best = null;
            for (net.minecraft.world.entity.Entity entity : client.level.getEntities(client.player,
                    client.player.getBoundingBox().inflate(16), value -> value instanceof net.minecraft.world.entity.monster.zombie.Zombie))
                if (best == null || client.player.distanceTo(entity) < client.player.distanceTo(best)) best = entity;
            return best.getUUID().toString();
        });
        JsonObject fight = new JsonObject();
        fight.addProperty("target_id", nearest);
        fight.addProperty("style", "fight");
        fight.addProperty("disengage_health", 0);
        java.util.List<String> deaths = new java.util.ArrayList<>();
        float[] lowest = {20.0f};
        try {
            String work = body.startCommand("engageEntity", fight, 1800);
            JsonObject terminal = body.terminal(work, 1800, () -> {
                lowest[0] = Math.min(lowest[0], server.computeOnServer(s -> s.getPlayerList().getPlayers().get(0).getHealth()));
                for (var entry : kinds.entrySet())
                    if (!deaths.contains(entry.getKey() + entry.getValue()) && goneOnServer(server, entry.getKey()))
                        deaths.add(entry.getKey() + entry.getValue());
            });
            java.util.List<String> order = deaths.stream().map(name -> name.substring(36)).toList();
            String said = "order=" + order + " lowest_health=" + lowest[0] + " " + ended(terminal);
            check(order.size() == 3 && "witch".equals(order.get(0)), "the witch first, then the zombies: " + said);
            return said;
        } finally {
            server.runCommand("kill @e[type=!minecraft:player]");
            server.runCommand("effect clear @p");
            server.runOnServer(s -> s.getPlayerList().getPlayers().get(0).setHealth(20.0f));
            server.runCommand(fill(x - 10, Y, z - 8, x + 13, Y + 3, z + 8, "air"));
        }
    }

    /**
     * How far a straight walk goes, as the Body says it: a wall six cells
     * east of the Body stops the walk at five, the open floor west of it goes
     * on to sixteen; a step stays four cells either way.
     */
    private static String fightUnitOpenCells(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        int x = start.getX(), z = start.getZ();
        server.runCommand(fill(x - 18, Y - 1, z - 3, x + 7, Y - 1, z + 3, "stone"));
        server.runCommand(fill(x - 18, Y, z - 3, x + 7, Y + 3, z + 3, "air"));
        server.runCommand(fill(x + 6, Y, z - 3, x + 6, Y + 2, z + 3, "stone"));
        try {
            standAt(context, server, start);
            context.waitTicks(5);
            java.util.Map<String, String> said = new java.util.TreeMap<>();
            for (var value : body.state().getAsJsonArray("steps")) {
                JsonObject step = value.getAsJsonObject();
                said.put(step.get("direction").getAsString(), step.get("cells").getAsInt() + "/"
                    + (step.has("open_cells") ? step.get("open_cells").getAsString() : "none"));
            }
            check("4/5".equals(said.get("east")) && "4/16".equals(said.get("west")),
                "straight walks as said, cells/open_cells: " + said);
            return said.toString();
        } finally {
            server.runCommand(fill(x + 6, Y, z - 3, x + 6, Y + 2, z + 3, "air"));
        }
    }

    /**
     * What the Body says of paces, set against the paces themselves on level
     * ground: a zombie and then a baby zombie run at the Body standing still,
     * and the moves_at each is given is within a tenth of what it ran; the
     * Body walks east and its walks_at is within a tenth of what it walked;
     * fed it says a sprint, hungry it says none.
     */
    private static String fightUnitPaceFacts(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand(fill(start.getX() - 2, Y - 1, start.getZ() - 4, start.getX() + 16, Y - 1, start.getZ() + 4, "stone"));
        server.runCommand(fill(start.getX() - 2, Y, start.getZ() - 4, start.getX() + 16, Y + 3, start.getZ() + 4, "air"));
        server.runCommand("kill @e[type=!minecraft:player]");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("difficulty easy");
        StringBuilder said = new StringBuilder();
        boolean paces = true;
        for (String baby : new String[] {"0b", "1b"}) {
            server.runCommand("summon minecraft:zombie " + (start.getX() + 14) + ".5 " + Y + " " + start.getZ()
                + ".5 {Silent:1b,PersistenceRequired:1b,CanPickUpLoot:0b,IsBaby:" + baby + "}");
            String id = waitForKind(context, "zombie");
            java.util.UUID uuid = java.util.UUID.fromString(id);
            java.util.function.Supplier<double[]> at = () -> server.computeOnServer(s -> {
                var zombie = s.overworld().getEntity(uuid);
                return zombie == null ? new double[] {Double.NaN, Double.NaN} : new double[] {zombie.getX(), zombie.getZ()};
            });
            // Under way once it has left its spot toward the Body.
            double[] from = null;
            for (int tick = 0; tick < 200 && from == null; tick++) {
                double[] now = at.get();
                if (now[0] < start.getX() + 13.0) from = now;
                else context.waitTicks(1);
            }
            check(from != null, "the zombie never ran at the Body (baby " + baby + ")");
            context.waitTicks(20);
            double[] to = at.get();
            double ran = Math.hypot(to[0] - from[0], to[1] - from[1]); // in one second
            double movesAt = -1.0;
            for (var value : body.state().getAsJsonArray("entities")) {
                JsonObject entity = value.getAsJsonObject();
                if (entity.has("id") && id.equals(entity.get("id").getAsString()) && entity.has("moves_at"))
                    movesAt = entity.get("moves_at").getAsDouble();
            }
            said.append("1b".equals(baby) ? " baby" : " zombie").append(" moves_at=").append(movesAt)
                .append(" ran=").append(Math.round(ran * 100.0) / 100.0);
            paces &= Math.abs(movesAt - ran) <= 0.1 * ran;
            server.runCommand("kill @e[type=minecraft:zombie]");
            context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(24),
                entity -> entity instanceof net.minecraft.world.entity.monster.zombie.Zombie).isEmpty(), 100);
        }
        standAt(context, server, start);
        context.runOnClient(client -> {
            client.player.setYRot(-90.0f);
            client.player.setXRot(0.0f);
            client.options.keySprint.setDown(false);
            client.player.setSprinting(false);
            client.options.keyUp.setDown(true);
        });
        context.waitTicks(10);
        double[] w0 = context.computeOnClient(client -> new double[] {client.player.getX(), client.player.getZ()});
        context.waitTicks(20);
        double[] w1 = context.computeOnClient(client -> new double[] {client.player.getX(), client.player.getZ()});
        boolean sprinted = context.computeOnClient(client -> client.player.isSprinting());
        context.runOnClient(client -> client.options.keyUp.setDown(false));
        double walked = Math.hypot(w1[0] - w0[0], w1[1] - w0[1]); // in one second
        JsonObject state = body.state();
        double walksAt = state.has("walks_at") ? state.get("walks_at").getAsDouble() : -1.0;
        boolean fedSprint = state.has("sprints_at");
        server.runOnServer(s -> s.getPlayerList().getPlayers().get(0).getFoodData().setFoodLevel(6));
        context.waitTicks(5);
        boolean hungrySprint = body.state().has("sprints_at");
        server.runOnServer(s -> s.getPlayerList().getPlayers().get(0).getFoodData().setFoodLevel(20));
        said.append(" walks_at=").append(walksAt).append(" walked=").append(Math.round(walked * 100.0) / 100.0)
            .append(" sprinted=").append(sprinted).append(" sprint_said_fed=").append(fedSprint).append(" hungry=").append(hungrySprint);
        check(paces && !sprinted && Math.abs(walksAt - walked) <= 0.1 * walked && fedSprint && !hungrySprint,
            "paces as said against as run:" + said);
        return said.toString().trim();
    }

    /**
     * A fight ends with the jump key held, as a jump for a falling blow
     * leaves it when the mob dies at once: once the run has ended the Body
     * lets go of the jump and stands, not hopping on by itself.
     */
    private static String fightUnitKeysLetGoAtEnd(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        standAt(context, server, start);
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("difficulty easy");
        int held = 0, hops = 0;
        BlockPos at = start.east(2);
        server.runCommand("summon minecraft:zombie " + at.getX() + ".5 " + Y + " " + at.getZ() + ".5 {NoAI:1b,Silent:1b,PersistenceRequired:1b,Health:1.0f}");
        String id = waitForKind(context, "zombie");
        JsonObject fight = new JsonObject();
        fight.addProperty("target_id", id);
        fight.addProperty("style", "fight");
        fight.addProperty("disengage_health", 0);
        String work = body.startCommand("engageEntity", fight, 400);
        context.runOnClient(client -> client.options.keyJump.setDown(true));
        JsonObject terminal = body.terminal(work, 440, () -> {});
        context.waitTicks(10);
        boolean wasGround = context.computeOnClient(client -> client.player.onGround());
        for (int tick = 0; tick < 40; tick++) {
            context.waitTicks(1);
            if (context.computeOnClient(client -> client.options.keyJump.isDown())) held++;
            boolean ground = context.computeOnClient(client -> client.player.onGround());
            if (wasGround && !ground) hops++;
            wasGround = ground;
        }
        context.runOnClient(client -> client.options.keyJump.setDown(false));
        check(held == 0 && hops == 0, "a fight ended with the jump held: jump held " + held + " of 40 ticks after, hops " + hops
            + ", ended " + ended(terminal));
        return "held=" + held + " hops=" + hops + " " + ended(terminal);
    }

    /** (g) A zombie (no AI) 10 blocks off behind a stone wall: engage allowed to break reaches and kills it. */
    private static String freeBodyEngageBehindWall(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X - 4, Y, FB_Z);
        BlockPos zombieAt = start.east(10);
        server.runCommand(fill(zombieAt.getX() - 2, Y - 1, zombieAt.getZ() - 2, zombieAt.getX() + 2, Y + 3, zombieAt.getZ() + 2, "stone"));
        server.runCommand(fill(zombieAt.getX() - 1, Y, zombieAt.getZ() - 1, zombieAt.getX() + 1, Y + 2, zombieAt.getZ() + 1, "air"));
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        standAt(context, server, start);
        String zombie = summonStillZombie(context, server, zombieAt);
        JsonObject fight = new JsonObject();
        fight.addProperty("target_id", zombie);
        fight.addProperty("disengage_health", 0);
        fight.addProperty("allow_break", true);
        JsonObject terminal = body.command("engageEntity", fight, 1600);
        boolean gone = server.computeOnServer(s -> {
            var entity = s.overworld().getEntity(java.util.UUID.fromString(zombie));
            return entity == null || !entity.isAlive();
        });
        check("killed".equals(terminal.has("reason") ? terminal.get("reason").getAsString() : "") && gone,
            "engage at the walled-in zombie ended " + ended(terminal) + " zombie_gone=" + gone + " body at " + feet(context));
        return "attacks=" + terminal.get("attacks") + " " + ended(terminal);
    }

    /**
     * Sealed in a 1x2 cobblestone cell, a pickaxe in hand and a zombie (no AI)
     * standing on the roof: engage without allow_break breaks no block of the
     * cell, and ends saying the target is not reachable without breaking one.
     */
    private static String freeBodyEngageFromSealedCell(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = new BlockPos(FB_X, Y, FB_Z);
        java.util.List<BlockPos> shell = sealIn(server, start, "cobblestone");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:iron_pickaxe");
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        standAt(context, server, start);
        String zombie = summonStillZombie(context, server, start.above(3));
        JsonObject fight = new JsonObject();
        fight.addProperty("target_id", zombie);
        fight.addProperty("style", "fight");
        fight.addProperty("sweep", false);
        fight.addProperty("disengage_health", 0);
        JsonObject terminal = body.command("engageEntity", fight, 1200);
        java.util.List<BlockPos> broken = new java.util.ArrayList<>();
        for (BlockPos pos : shell) if (!"cobblestone".equals(block(server, pos))) broken.add(pos);
        check(broken.isEmpty(), "engage broke the cell at " + broken + ": " + ended(terminal));
        check("failed".equals(terminal.get("status").getAsString())
                && "not_reachable_without_breaking".equals(terminal.get("reason").getAsString())
                && terminal.has("blocks_to_break") && terminal.get("blocks_to_break").getAsInt() == 1
                && !terminal.get("allow_break").getAsBoolean(),
            "the walled-off fight did not say it is unreachable without breaking: " + terminal);
        return "blocks_to_break=" + terminal.get("blocks_to_break") + " " + ended(terminal);
    }

    /**
     * A 1x1 column 32 blocks over the floor, a skeleton across the gap: the
     * Body's own moves keep it on the column. A step asked toward a cell off
     * the top is not taken; stepping down the column at its side reads the
     * fall as the one block onto the column, and no instinct starts; thrown
     * off, the fall is read where the throw carries it, not under where it
     * left.
     */
    private static void pillarOverDrop(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 2, cz = Z + 9, top = Y + 32;
        java.util.List<String> problems = new java.util.ArrayList<>();
        try {
            server.runCommand("kill @e[type=!player]");
            server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
            server.runCommand("difficulty easy");
            server.runCommand("time set day");
            server.runCommand("clear @p");
            server.runCommand("effect give @p minecraft:resistance 120 4 true");
            server.runCommand(fill(cx, Y, cz, cx, top - 1, cz, "cobblestone"));
            server.runCommand("summon minecraft:skeleton " + (cx + 6) + ".5 " + Y + " " + (cz - 5) + ".5 {NoAI:1b,PersistenceRequired:1b}");
            waitForKind(context, "skeleton");

            // A step toward a cell off the top, as a step chosen from an older frame asks.
            standOnTop(context, server, cx + 0.5, top, cz + 0.5);
            JsonArray off = new JsonArray();
            off.add(cx + 3); off.add(top); off.add(cz);
            JsonObject step = new JsonObject();
            step.add("target", off);
            JsonObject stepped = body.command("stepTo", step, 100);
            context.waitTicks(30);
            double[] after = context.computeOnClient(client -> new double[] {client.player.getX(), client.player.getY(), client.player.getZ()});
            boolean kept = after[1] >= top - 0.01 && Math.floor(after[0]) == cx && Math.floor(after[2]) == cz;
            String stepSaid = "step " + stepped.get("status") + " " + stepped.get("reason") + " at "
                + String.format("%.2f %.2f %.2f", after[0], after[1], after[2]);
            System.out.println("MINEBOT_PILLAR " + (kept ? "PASS" : "FAIL") + " stepOffTop " + stepSaid);
            if (!kept) problems.add("a step left the column top: " + stepSaid);

            // Down the column at its side: the feet cell is beside the column, the body over it.
            server.runCommand("give @p minecraft:water_bucket 1");
            standOnTop(context, server, cx + 1.2, top, cz + 0.5);
            long start = context.computeOnClient(client -> client.level.getGameTime());
            server.runCommand("setblock " + cx + " " + (top - 1) + " " + cz + " minecraft:air");
            java.util.List<String> falls = new java.util.ArrayList<>(), instincts = new java.util.ArrayList<>();
            java.util.Set<Long> ends = new java.util.HashSet<>();
            String active = null;
            double deepest = 0.0;
            boolean airborne = false;
            for (int tick = 0; tick < 60; tick++) {
                JsonObject state = body.state();
                if (state.has("fall") && state.get("fall").isJsonObject()) {
                    JsonObject fall = state.getAsJsonObject("fall");
                    falls.add(fall.toString());
                    double below = fall.has("ground_below") ? fall.get("ground_below").getAsDouble() : Double.POSITIVE_INFINITY;
                    deepest = Math.max(deepest, below);
                }
                JsonObject instinct = state.getAsJsonObject("instinct");
                String now = instinct.get("active").isJsonNull() ? null : instinct.get("active").getAsString();
                if (now != null && !now.equals(active)) instincts.add("active " + now);
                active = now;
                JsonObject last = lastInstinct(state);
                long end = last == null ? Long.MIN_VALUE : state.get("game_time").getAsLong() - last.get("ago_ticks").getAsLong();
                if (last != null && end >= start && ends.add(end)) {
                    instincts.add(last.get("kind").getAsString() + " " + last.get("outcome").getAsString());
                }
                boolean ground = context.computeOnClient(client -> client.player.onGround());
                airborne |= !ground;
                if (airborne && ground && tick > 10) break;
                context.waitTick();
            }
            double[] down = context.computeOnClient(client -> new double[] {client.player.getX(), client.player.getY(), client.player.getZ()});
            boolean onColumn = down[1] >= top - 1.01 && down[1] <= top - 0.99;
            boolean read = deepest <= 2.0 && !falls.isEmpty();
            String downSaid = "falls " + falls + " instincts " + instincts + " at " + String.format("%.2f %.2f %.2f", down[0], down[1], down[2]);
            System.out.println("MINEBOT_PILLAR " + (onColumn && read && instincts.isEmpty() ? "PASS" : "FAIL") + " stepDownAtSide " + downSaid);
            if (!onColumn) problems.add("down the column's side, the Body left it: " + downSaid);
            if (!read) problems.add("a one-block step down the column was read as a fall of " + deepest + ": " + downSaid);
            if (!instincts.isEmpty()) problems.add("an instinct took the Body on a one-block step down: " + downSaid);

            // Thrown east off the top: where the fall ends is where the throw carries it.
            server.runCommand("clear @p");
            server.runCommand(fill(cx, top - 1, cz, cx, top - 1, cz, "cobblestone"));
            standOnTop(context, server, cx + 0.5, top, cz + 0.5);
            context.runOnClient(client -> client.player.setDeltaMovement(1.4, 0.4, 0.0));
            JsonObject thrown = null;
            double thrownX = Double.NaN;
            for (int tick = 0; tick < 80 && thrown == null; tick++) {
                context.waitTick();
                JsonObject state = body.state();
                if (state.has("fall") && state.get("fall").isJsonObject() && state.getAsJsonObject("fall").has("landing_cell")) {
                    thrown = state.getAsJsonObject("fall");
                    thrownX = context.computeOnClient(client -> client.player.getX());
                }
            }
            context.waitFor(client -> client.player.onGround(), 200);
            BlockPos landed = context.computeOnClient(client -> client.player.blockPosition().below());
            int saidX = thrown == null ? Integer.MIN_VALUE : thrown.getAsJsonArray("landing_cell").get(0).getAsInt();
            boolean ahead = thrown != null && saidX > Math.floor(thrownX) && Math.abs(saidX - landed.getX()) <= 1;
            String throwSaid = "fall " + thrown + " read at x " + String.format("%.2f", thrownX) + ", landed on " + landed;
            System.out.println("MINEBOT_PILLAR " + (ahead ? "PASS" : "FAIL") + " thrownOff " + throwSaid);
            if (!ahead) problems.add("thrown off, the fall was not read where it ended: " + throwSaid);
        } finally {
            server.runCommand("kill @e[type=minecraft:skeleton]");
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5 -90 0");
            server.runCommand(fill(cx, Y, cz, cx, top, cz, "air"));
            server.runCommand("effect clear @p");
            server.runCommand("clear @p");
            server.runCommand("difficulty peaceful");
            arena(server);
        }
        check(problems.isEmpty(), String.join("; ", problems));
    }

    /** The player put standing at this point on top of a block, and settled there. */
    /**
     * At the bottom of a 1x1 shaft dug 15 blocks into a block of stone, the
     * ground is the stone's top around the shaft, not the floor of the
     * Body's own emptied column; the sky is still seen straight up the shaft.
     */
    private static void groundAroundShaft(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 2, cz = Z + 9, depth = 15;
        try {
            server.runCommand(fill(cx - 3, Y - 1, cz - 3, cx + 3, Y + depth - 1, cz + 3, "stone"));
            server.runCommand(fill(cx, Y, cz, cx, Y + depth - 1, cz, "air"));
            standOnTop(context, server, cx + 0.5, Y, cz + 0.5);
            JsonObject surface = body.state().getAsJsonObject("surface");
            boolean ok = surface.get("ground_y").getAsInt() == Y + depth
                && surface.get("height_from_ground").getAsInt() == -depth
                && "open".equals(surface.get("sky").getAsString());
            System.out.println("MINEBOT_END " + (ok ? "PASS" : "FAIL") + " groundAroundShaft surface=" + surface);
            if (!ok) throw new AssertionError("ground at the bottom of a 1x1 shaft: " + surface);
        } finally {
            server.runCommand(fill(cx - 3, Y, cz - 3, cx + 3, Y + depth - 1, cz + 3, "air"));
        }
    }

    private static void standOnTop(ClientGameTestContext context, TestServerContext server, double x, int y, double z) {
        server.runCommand(String.format(java.util.Locale.ROOT, "tp @p %.2f %d %.2f -90 0", x, y, z));
        context.waitFor(client -> client.player.onGround() && Math.abs(client.player.getY() - y) < 0.01
            && Math.abs(client.player.getX() - x) < 0.01, 100);
        context.waitTicks(5);
    }

    private static void spatialSense(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        context.waitFor(client -> client.player.blockPosition().equals(new BlockPos(X + 3, Y, Z + 4)), 100);
        // From (3, Y, 4): north has a two-high wall, east goes up one step,
        // west reaches a two-block-deep gap, and water occupies the south slice.
        server.runCommand(fill(X + 3, Y, Z + 2, X + 3, Y + 1, Z + 2, "stone"));
        server.runCommand(fill(X + 4, Y, Z + 4, X + 5, Y, Z + 4, "stone"));
        server.runCommand(fill(X + 1, Y - 2, Z + 4, X + 1, Y - 1, Z + 4, "air"));
        server.runCommand("setblock " + (X + 1) + " " + (Y - 3) + " " + (Z + 4) + " minecraft:stone");
        server.runCommand("setblock " + (X + 3) + " " + (Y - 1) + " " + (Z + 5) + " minecraft:water");
        context.waitFor(client -> client.level.getBlockState(new BlockPos(X + 3, Y, Z + 2)).isSolid()
            && client.level.getBlockState(new BlockPos(X + 5, Y, Z + 4)).isSolid()
            && client.level.getBlockState(new BlockPos(X + 1, Y - 2, Z + 4)).isAir()
            && client.level.getBlockState(new BlockPos(X + 1, Y - 3, Z + 4)).isSolid()
            && client.level.getFluidState(new BlockPos(X + 3, Y - 1, Z + 5)).isSource(), 100);
        JsonObject state = body.state();
        JsonObject sense = state.getAsJsonObject("spatial_sense");
        JsonObject box = new JsonObject();
        box.add("start", xyz(new BlockPos(X + 3, Y - 1, Z + 4)));
        box.add("end", xyz(new BlockPos(X + 3, Y - 1, Z + 5)));
        JsonArray cells = body.worldRead("blockBatch", box).getAsJsonObject("data").getAsJsonArray("blocks");
        check(cells.size() == 2, "expected both cells " + cells);
        for (var cell : cells) {
            check(state.getAsJsonArray("block_cells").contains(cell), "missing snapshot cell " + cell);
            JsonObject single = body.worldRead("blockAt", cell.getAsJsonObject()).getAsJsonObject("data");
            for (String extra : java.util.List.of("snapshot_id", "snapshot_seq", "sampled_at_ms", "interaction_ready")) single.remove(extra);
            check(single.equals(cell), "batch differs from blockAt " + single + " vs " + cell);
        }
        JsonObject condition = params("fluid", "water");
        condition.addProperty("fluid_source", true);
        box.add("condition", condition);
        JsonArray sources = body.worldRead("blockBatch", box).getAsJsonObject("data").getAsJsonArray("blocks");
        check(sources.size() == 1 && sources.get(0).equals(cells.get(1)), "wrong source cells " + sources);
        check(sense != null, "spatial sense missing");
        JsonArray rays = sense.getAsJsonArray("rays");
        check(rays.size() == 8, "spatial rays missing " + sense);
        JsonObject north = rays.get(0).getAsJsonObject(), east = rays.get(2).getAsJsonObject(),
            west = rays.get(6).getAsJsonObject();
        check(north.get("walkable").getAsInt() == 1 && north.get("blocker").getAsString().equals("2:S"),
            "north wall: " + north);
        check(east.get("height_change").getAsInt() == 1 && east.get("walkable").getAsInt() == 2,
            "east step: " + east);
        check(west.get("walkable").getAsInt() == 1 && west.get("drop").getAsString().equals("2:2"),
            "west drop: " + west);
        JsonObject slices = sense.getAsJsonObject("slices");
        check(slices.size() == 4 && slices.getAsJsonArray("feet").get(1).getAsString().charAt(3) == 'S'
            && slices.getAsJsonArray("below").get(4).getAsString().charAt(3) == 'W', "spatial slices: " + slices);
        System.out.println("MINEBOT_SPATIAL_SENSE PASS scan_us=" + sense.get("elapsed_us").getAsLong());
        arena(server);
    }

    private static double nearestEnemy(JsonObject state) {
        double nearest = Double.POSITIVE_INFINITY;
        for (var item : state.getAsJsonArray("entities")) {
            var entity = item.getAsJsonObject();
            if (entity.get("hostile").getAsBoolean()) nearest = Math.min(nearest, Math.sqrt(entity.get("dist2").getAsDouble()));
        }
        return nearest;
    }

    private static void escapeArena(ClientGameTestContext context, TestServerContext server, BodyIpc body, String which) {
        server.runOnServer(s -> s.overworld().getGameRules().set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s));
        server.runCommand("difficulty normal");
        server.runCommand("time set midnight");
        server.runCommand("kill @e[type=!minecraft:player]");
        boolean cave = which.equals("escapeCave"), water = which.equals("escapeWater");
        if (which.equals("escapeCobweb")) {
            escapeCobweb(context, server, body);
            return;
        }
        if (which.equals("escapeSlope")) {
            escapeSlope(context, server, body);
            return;
        }
        if (which.equals("escapeDescent")) {
            escapeDescent(context, server, body);
            return;
        }
        if (cave) {
            // A two-high dead end, the only exit occupied. No path through or over the walls.
            server.runCommand(fill(X - 3, Y, Z + 3, X + 4, Y + 2, Z + 5, "stone"));
            server.runCommand(fill(X - 2, Y, Z + 4, X + 3, Y + 1, Z + 4, "air"));
            server.runCommand("summon zombie 2.5 120 4.5 {NoAI:1b}");
            server.runCommand("summon zombie 1.5 120 4.5");
        } else if (water) {
            server.runCommand(fill(X - 5, Y, Z - 5, X + 13, Y, Z + 11, "water"));
            server.runCommand("summon drowned -1.5 120 4.5");
        } else {
            server.runCommand("summon zombie -1.5 120 3.5");
            server.runCommand("summon zombie -1.5 120 5.5");
            server.runCommand("summon skeleton -3.5 120 4.5");
        }
        context.waitTicks(12);
        JsonObject before = body.state();
        double initial = nearestEnemy(before);
        check(initial <= 8 && before.get("escape") instanceof JsonObject, which + " missing threat/plan: " + before);
        JsonObject escape = before.getAsJsonObject("escape");
        if (cave) {
            check(!escape.has("to") && escape.has("reason") && "no_escape".equals(escape.get("reason").getAsString()),
                "exit through a zombie or stone: " + escape);
            return;
        }
        check(escape.has("to"), which + " has a clear lane: " + escape);
        JsonArray to = escape.getAsJsonArray("to");
        JsonObject done = body.awaitCommand(body.startEscape(to, 80), 100);
        JsonObject after = body.state();
        double hp = after.get("health").getAsDouble(), gap = nearestEnemy(after);
        System.out.println(which + " gap=" + initial + " -> " + gap + " damage=" + (before.get("health").getAsDouble() - hp));
        check("completed".equals(done.get("status").getAsString()) && hp > 0 && gap > initial,
            which + " did not gain distance: " + escape + " " + done);
    }

    /** The first step of a longer escape goes down one block. The walker can cross
     * its column in the air and land a cell beyond it, still short of the goal. */
    private static void escapeDescent(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("fill 1 118 -2 5 123 17 stone");
        server.runCommand("fill 3 120 -1 3 122 4 air");
        server.runCommand("fill 3 119 5 3 122 16 air");
        server.runCommand("summon creeper 3.5 120 0.5 {NoAI:1b,PersistenceRequired:1b}");
        waitForKind(context, "creeper");
        runDescent(context, server, body, false);
        runDescent(context, server, body, true);
        System.out.println("MINEBOT_FREEBODY PASS escapeDescent reached both goals");
    }

    private static void runDescent(ClientGameTestContext context, TestServerContext server, BodyIpc body, boolean flight) {
        server.runCommand("tp @p 3.47 120 4.65 0 0");
        context.waitTicks(12);
        JsonObject escape = body.state().getAsJsonObject("escape");
        check(escape != null && escape.has("to") && escape.has("first_step"), "no escape plan: " + escape);
        JsonArray to = escape.getAsJsonArray("to");
        JsonObject first = escape.getAsJsonObject("first_step");
        check("MovementDescend".equals(first.get("movement").getAsString())
            && first.getAsJsonArray("to").get(2).getAsInt() == 5 && to.get(2).getAsInt() >= 9,
            "expected a descent then a run along the passage: " + escape);
        String id = flight ? body.startFlight(to, 228, 10.0, 0.0) : body.startEscape(to, 100);
        JsonObject done = body.awaitCommand(id, 260);
        context.waitTicks(5);
        BlockPos after = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().blockPosition());
        System.out.println("escapeDescent flight=" + flight + " plan=" + escape + " after=" + after + " reason=" + done.get("reason")
            + " nav=" + done.get("navigation") + " events=" + done.get("path_events"));
        // Flight may extend its goal along the same corridor.
        int targetZ = to.get(2).getAsInt();
        check("completed".equals(done.get("status").getAsString())
            && after.getX() == to.get(0).getAsInt() && after.getY() == to.get(1).getAsInt()
            && (flight ? after.getZ() >= targetZ : after.getZ() == targetZ),
            "did not continue from the descending step to " + to + " at " + after);
    }

    /**
     * A cave corridor one wide: a creeper on a ledge three up at its west end, a pit three deep at the ledge's foot,
     * the floor running east to a wall. Measured in three axes the pit bottom was the farthest cell (it gains height
     * only, under the creeper); across the ground it gains nothing. The way out is east along the floor, and the walk
     * to it gets there: the cell named is one the path finder walks to.
     */
    private static void escapeSlope(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand(fill(X - 3, Y - 4, Z + 1, X + 6, Y + 5, Z + 7, "air"));
        server.runCommand(fill(X - 3, Y - 5, Z + 1, X + 6, Y - 1, Z + 7, "stone"));
        // The corridor: walls north and south, a wall at its east end, the ledge column at its west end.
        server.runCommand(fill(X - 1, Y, Z + 3, X + 4, Y + 2, Z + 3, "stone"));
        server.runCommand(fill(X - 1, Y, Z + 5, X + 4, Y + 2, Z + 5, "stone"));
        server.runCommand(fill(X + 4, Y, Z + 4, X + 4, Y + 2, Z + 4, "stone"));
        server.runCommand(fill(X - 1, Y, Z + 4, X - 1, Y + 2, Z + 4, "stone"));
        // The pit at the ledge's foot.
        server.runCommand(fill(X, Y - 3, Z + 4, X, Y - 1, Z + 4, "air"));
        server.runCommand("tp @p " + (X + 1) + ".5 " + Y + " " + (Z + 4) + ".5");
        server.runCommand("summon creeper " + (X - 1) + ".5 " + (Y + 3) + " " + (Z + 4) + ".5 {NoAI:1b,PersistenceRequired:1b}");
        waitForKind(context, "creeper");
        context.waitTicks(20);
        JsonObject before = body.state();
        JsonObject escape = before.getAsJsonObject("escape");
        check(escape != null && escape.has("to"), "no way out along the corridor: " + escape);
        JsonArray to = escape.getAsJsonArray("to");
        double creeperX = X - 0.5;
        double gainedAcross = Math.abs(to.get(0).getAsInt() + 0.5 - creeperX) - Math.abs(X + 1.5 - creeperX);
        check(to.get(1).getAsInt() == Y && gainedAcross > 0, "the way out went down the pit under the creeper: " + escape);
        JsonObject done = body.awaitCommand(body.startEscape(to, 80), 100);
        BlockPos after = context.computeOnClient(client -> client.player.blockPosition());
        System.out.println("escapeSlope escape=" + escape + " done=" + done + " at=" + after);
        check("completed".equals(done.get("status").getAsString()) && after.getX() > X + 1,
            "the walk to the way out did not get there: " + escape + " " + done + " at " + after);
        server.runCommand("kill @e[type=minecraft:creeper]");
        System.out.println("escapeSlope PASS to=" + to);
    }

    /**
     * Webbed in a cobweb ringed by one-block steps, the Body cannot jump out: the fact says the level step east,
     * and the run takes it. With that way walled too, the fact says the held jump and gives no destination.
     */
    private static void escapeCobweb(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int fx = X + 3, fz = Z + 4;
        server.runCommand(fill(fx - 1, Y, fz - 1, fx + 1, Y, fz + 1, "stone"));
        server.runCommand(fill(fx + 1, Y, fz, fx + 1, Y, fz, "air"));
        server.runCommand(fill(fx, Y, fz, fx, Y, fz, "cobweb"));
        server.runCommand("tp @p " + fx + ".5 " + Y + " " + fz + ".5");
        server.runCommand("summon zombie " + (fx - 4) + ".5 " + Y + " " + fz + ".5 {NoAI:1b}");
        context.waitTicks(20);
        JsonObject escape = body.state().getAsJsonObject("escape");
        check(escape != null && escape.has("to") && escape.has("first_step"), "no plan out of the cobweb: " + escape);
        JsonObject first = escape.getAsJsonObject("first_step");
        check("viable".equals(first.get("start").getAsString()) && first.getAsJsonArray("to").get(1).getAsInt() == Y
            && !"MovementAscend".equals(first.get("movement").getAsString()), "a held jump said as the way out: " + escape);
        JsonObject done = body.awaitCommand(body.startEscape(escape.getAsJsonArray("to"), 80), 200);
        BlockPos after = context.computeOnClient(client -> client.player.blockPosition());
        System.out.println("escapeCobweb first=" + first + " done=" + done + " at=" + after);
        check(!after.equals(new BlockPos(fx, Y, fz)), "the Body never left the cobweb: " + done + " " + escape);
        // Walled in level, only the held jumps are left: no usable start, and the held step is named.
        server.runCommand("kill @e[type=!minecraft:player]");
        server.runCommand(fill(fx - 1, Y, fz - 1, fx + 1, Y, fz + 1, "stone"));
        server.runCommand(fill(fx, Y, fz, fx, Y, fz, "cobweb"));
        server.runCommand("tp @p " + fx + ".5 " + Y + " " + fz + ".5");
        server.runCommand("summon zombie " + (fx - 4) + ".5 " + Y + " " + fz + ".5 {NoAI:1b}");
        context.waitTicks(20);
        JsonObject held = body.state().getAsJsonObject("escape");
        check(held != null && !held.has("to") && "escape_start_blocked".equals(held.get("reason").getAsString())
            && "cobweb".equals(held.getAsJsonObject("first_step").get("blocked").getAsString())
            && "MovementAscend".equals(held.getAsJsonObject("first_step").get("movement").getAsString()),
            "a held start said as free: " + held);
        System.out.println("escapeCobweb PASS held=" + held);
    }

    /** Horizontal waypoints can ascend and descend on the existing terrain. */
    private static void horizontalWaypoints(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        server.runCommand("difficulty normal");
        server.runCommand("clear @p");
        server.runCommand("give @p cobblestone 32");
        server.runCommand(fill(5, Y, -6, 14, Y, 12, "stone"));
        server.runCommand(fill(7, Y + 1, -6, 14, Y + 1, 12, "stone"));
        standAt(context, server, new BlockPos(0, Y, 4));
        context.waitFor(c -> countItem(c, "cobblestone") == 32, 100);
        for (String goal : new String[]{"xz:11:4", "xz_near:-2:4:2"}) {
            JsonObject result = body.awaitCommand(body.startObjective(goal, 300), 360);
            check("completed".equals(result.get("status").getAsString()), "walk to " + goal + " ended " + result);
            context.waitTicks(6);
            BlockPos end = context.computeOnClient(c -> c.player.blockPosition());
            boolean arrived = goal.startsWith("xz:") ? end.equals(new BlockPos(11, Y + 2, 4))
                : end.getY() == Y && Math.hypot(end.getX() + 2, end.getZ() - 4) <= 2;
            check(arrived, "horizontal waypoint ended at " + end + " for " + goal);
            check(context.computeOnClient(c -> countItem(c, "cobblestone") == 32), "built up to an unstated height");
            System.out.println("MINEBOT_STEP horizontal goal=" + goal + " at=" + end);
        }
        System.out.println("MINEBOT_STEP PASS horizontalWaypoints");
    }

    /** One protective choice in the Overworld. The Body can move or stop burning before the click. */
    private static void fireHandoff(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("difficulty normal");
        boolean passed = true;
        for (String situation : new String[] {"standing", "displaced", "out"}) {
            arena(server);
            server.runCommand("clear @p");
            int x = situation.equals("displaced") ? 9 : 3;
            server.runCommand("tp @p " + x + ".5 120 4.5");
            server.runCommand("give @p iron_sword");
            server.runCommand("give @p water_bucket");
            context.waitFor(client -> client.player.onGround() && !client.player.isInWater()
                && client.player.blockPosition().getX() == x && countItem(client, "water_bucket") == 1, 120);
            boolean burning = !situation.equals("out");
            server.runOnServer(s -> {
                var p = s.getPlayerList().getPlayers().getFirst();
                p.setHealth(20.0F);
                p.setRemainingFireTicks(burning ? 300 : 0);
            });
            context.waitFor(client -> client.player.isOnFire() == burning, 80);
            // The observation that offered the action was made at (3,120,4).
            JsonObject result = ConfinedWorkClientGameTest.runProcess(
                context, "__reflex_put_out_fire", "{\"stand\":[3,119,4]}", 500, null);
            context.waitTicks(4);
            boolean onFire = context.computeOnClient(client -> client.player.isOnFire());
            boolean water = context.computeOnClient(client -> client.level.getBlockState(
                new BlockPos(x, Y, 4)).getFluidState().isSource());
            int full = context.computeOnClient(client -> countItem(client, "water_bucket"));
            boolean correct = !onFire && (burning == result.get("success").getAsBoolean())
                && water == burning && full == (burning ? 0 : 1);
            System.out.println("MINEBOT_FIRE " + situation + " success=" + result.get("success")
                + " reason=" + result.get("reason") + " burning=" + onFire + " source=" + water
                + " full=" + full + " correct=" + correct);
            passed &= correct;
        }
        check(passed, "water at the new footing only while still burning");
    }

    /** A measured stock and a carried stack of the source block. Exercise the live Python collector. */
    private static void stockpile(ClientGameTestContext context, TestServerContext server, boolean fortune) {
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p weapon.mainhand with minecraft:diamond_shovel");
        if (fortune) server.runCommand("enchant @p minecraft:fortune 3");
        server.runCommand("give @p gravel 16");
        server.runCommand("give @p flint 3");
        server.runCommand("fill 5 120 -3 12 121 11 minecraft:gravel");
        context.waitFor(client -> countItem(client, "gravel") == 16 && countItem(client, "flint") == 3, 200);
        JsonObject request = new JsonObject();
        request.addProperty("item", "flint");
        request.addProperty("count", 8);
        JsonObject receipt = ConfinedWorkClientGameTest.runProcess(
            context, "collect_resource", request.toString(), 3600, null);
        int have = context.computeOnClient(client -> countItem(client, "flint"));
        int gravel = context.computeOnClient(client -> countItem(client, "gravel"));
        System.out.println("MINEBOT_SUPPLY flint=" + have + " gravel=" + gravel + " " + receipt.get("reason"));
        check(have >= 8 && receipt.get("success").getAsBoolean(), "collect_resource flint " + receipt);
        // A deficit of 29 needs eight batches. The three already owned stay in the bag.
        // Loose drops can still arrive after the inventory goal was met. Count at the bench.
        server.runCommand("tp @p -3.5 120 4.5");
        server.runCommand("setblock -5 120 4 crafting_table");
        server.runCommand("give @p arrow 3");
        server.runCommand("give @p feather 8");
        server.runCommand("give @p stick 11");
        server.runCommand("give @p string 3");
        context.waitFor(client -> countItem(client, "string") == 3 && client.player.getX() < 0, 100);
        int atBench = context.computeOnClient(client -> countItem(client, "flint"));
        JsonObject arrows = ConfinedWorkClientGameTest.runProcess(
            context, "craft_item", "{\"item\":\"arrow\",\"count\":29}", 1200, null);
        int after = context.computeOnClient(client -> countItem(client, "arrow"));
        int spent = atBench - context.computeOnClient(client -> countItem(client, "flint"));
        int feathers = context.computeOnClient(client -> countItem(client, "feather"));
        System.out.println("MINEBOT_SUPPLY arrows=" + after + " flint=" + atBench + " spent=" + spent
            + " feathersLeft=" + feathers + " " + arrows.get("reason"));
        check(arrows.get("success").getAsBoolean() && after == 35 && spent == 8 && feathers == 0,
            "arrow recipe " + arrows);
        JsonObject bow = ConfinedWorkClientGameTest.runProcess(
            context, "craft_item", "{\"item\":\"bow\",\"count\":1}", 1200, null);
        int bows = context.computeOnClient(client -> countItem(client, "bow"));
        System.out.println("MINEBOT_SUPPLY bows=" + bows + " " + bow.get("reason"));
        check(bow.get("success").getAsBoolean() && bows == 1
            && context.computeOnClient(client -> countItem(client, "string")) == 0
            && context.computeOnClient(client -> countItem(client, "stick")) == 0,
            "bow recipe " + bow);
    }

    private static void arena(TestServerContext server) {
        server.runCommand(fill(X - 6, Y - 1, Z - 6, X + 14, Y + 6, Z + 12, "air"));
        server.runCommand(fill(X - 6, Y - 2, Z - 6, X + 14, Y - 1, Z + 12, "stone"));
    }

    /** Bucket and fire uses and meals failed
     * because the item was put into slot 0 and Baritone put the pickaxe back. */
    private static void heldItemSurvivesBaritone(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        fullHotbar(context, server);
        body.primitive("selectItem", params("item", "water_bucket"));
        String right = inventory(context) + " | server " + serverInventory(server);
        settle(context, () -> false);
        String held = context.computeOnClient(client -> path(client.player.getMainHandItem()));
        check("water_bucket".equals(held), "after selectItem with a full hotbar the hand holds " + held
            + "; right after: " + right + "; 100 ticks later: " + inventory(context) + " | server " + serverInventory(server));
    }

    private static void bucketFillsFromSource(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos source = new BlockPos(X + 5, Y - 1, Z + 4);
        server.runCommand("setblock " + source.getX() + " " + source.getY() + " " + source.getZ() + " minecraft:water");
        fullHotbar(context, server);
        use(context, body, "bucket", source.getX() + 0.5, Y - 0.05, source.getZ() + 0.5);
        settle(context, () -> countItem(context, "water_bucket") == 2 && "air".equals(block(server, source)));
        check(countItem(context, "water_bucket") == 2, "the bucket was not filled: " + inventory(context));
        check("air".equals(block(server, source)), "the water source is still " + block(server, source));
    }

    /** Seagrass holds water that an empty bucket cannot take: the Body names
     * a water source in reach there, then not once seagrass stands in it. */
    private static void seagrassIsNoWaterSourceInReach(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        // The floor block beside the one the Body stands on: its top faces the Body's eyes.
        BlockPos cell = new BlockPos(X + 4, Y - 1, Z + 4);
        String at = cell.getX() + " " + cell.getY() + " " + cell.getZ();
        String floor = block(server, cell);
        server.runCommand("setblock " + at + " minecraft:water");
        check(namesWaterSourceWithin(context, body, cell, true), "the water source in reach was not named: " + body.state());
        server.runCommand("setblock " + at + " minecraft:seagrass");
        settle(context, () -> "seagrass".equals(block(server, cell)));
        check("seagrass".equals(block(server, cell)), "the cell is " + block(server, cell));
        check(namesWaterSourceWithin(context, body, cell, false),
            "seagrass was named a water source in reach: " + body.state().get("water_source_in_reach"));
        server.runCommand("setblock " + at + " minecraft:" + floor);
    }

    /** Whether the state comes to name (or to stop naming) the cell as the water source in reach within 60 ticks. */
    private static boolean namesWaterSourceWithin(ClientGameTestContext context, BodyIpc body, BlockPos cell, boolean named) {
        for (int tick = 0; tick < 60; tick++) {
            JsonObject state = body.state();
            JsonArray source = state.has("water_source_in_reach") ? state.getAsJsonArray("water_source_in_reach") : null;
            boolean names = source != null && source.size() == 3 && source.get(0).getAsInt() == cell.getX()
                && source.get(1).getAsInt() == cell.getY() && source.get(2).getAsInt() == cell.getZ();
            if (names == named) return true;
            context.waitTick();
        }
        return false;
    }

    /** Liquid goes into the cell in front of the clicked face (AltoClef's casts). */
    private static void waterPouredThroughAFloorFace(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos cell = new BlockPos(X + 7, Y, Z + 4);
        fullHotbar(context, server);
        use(context, body, "water_bucket", cell.getX() + 0.5, Y - 0.01, cell.getZ() + 0.5);
        settle(context, () -> "water".equals(block(server, cell)));
        check("water".equals(block(server, cell)), "the cell above the clicked floor is " + block(server, cell));
        server.runCommand("setblock " + cell.getX() + " " + cell.getY() + " " + cell.getZ() + " minecraft:air");
    }

    private static void pourDestination(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos feet = new BlockPos(X + 3, Y, Z + 4);
        BlockPos mould = feet.south(2);
        server.runCommand("clear @p");
        server.runCommand(fill(X + 2, Y - 1, Z + 3, X + 4, Y, Z + 7, "stone"));
        server.runCommand(fill(X + 2, Y, Z + 3, X + 4, Y + 2, Z + 7, "air"));
        server.runCommand("give @p minecraft:lava_bucket");
        standAt(context, server, feet);
        context.waitFor(client -> countItem(client, "lava_bucket") == 1, 120);
        JsonObject use = params("item", "lava_bucket");
        use.addProperty("mode", "once");
        // A generic click can hit a wall beside the player's head or the floor
        // at their feet, even when the original aim was somewhere farther away.
        BlockPos wall = feet.above().north();
        server.runCommand("setblock " + wall.getX() + " " + wall.getY() + " " + wall.getZ() + " stone");
        context.waitFor(client -> !client.level.getBlockState(wall).isAir(), 100);
        for (BlockPos support : new BlockPos[]{wall, feet.below()}) {
            JsonObject look = new JsonObject();
            look.add("target", xyz(net.minecraft.world.phys.Vec3.atCenterOf(support)));
            body.primitive("lookAt", look);
            context.waitTicks(3);
            JsonObject held = params("mode", "continuous");
            held.addProperty("ticks", 12);
            for (JsonObject action : new JsonObject[]{use, held}) {
                JsonObject terminal = body.command("useItem", action, 100);
                check("lava_would_hit_body".equals(terminal.get("reason").getAsString())
                    && context.computeOnClient(client -> countItem(client, "lava_bucket") == 1)
                    && "air".equals(block(server, feet)) && "air".equals(block(server, feet.above())),
                    "unguarded pour: " + terminal);
            }
            JsonObject primitive = body.primitiveReply("useItem", new JsonObject());
            check(primitive.toString().contains("lava_would_hit_body"), "unguarded primitive: " + primitive);
        }
        server.runCommand("setblock " + wall.getX() + " " + wall.getY() + " " + wall.getZ() + " air");
        for (BlockPos dest : new BlockPos[]{feet, feet.east(), mould}) {
            BlockPos support = dest.equals(mould) ? mould.below() : feet.below();
            use.add("use_target", xyz(support));
            use.add("effect_cell", xyz(dest));
            JsonObject look = new JsonObject();
            look.add("target", xyz(net.minecraft.world.phys.Vec3.atBottomCenterOf(support.above()).add(0, -0.01, 0)));
            body.primitive("lookAt", look);
            context.waitTicks(3);
            JsonObject terminal = body.command("useItem", use, 100);
            if (dest.equals(mould)) {
                settle(context, () -> "lava".equals(block(server, mould)));
                check("completed".equals(terminal.get("status").getAsString()) && "lava".equals(block(server, mould)),
                    "the named mould was not filled: " + ended(terminal));
            } else {
                String reason = dest.equals(feet) ? "lava_would_hit_body" : "pour_face_changed";
                check(reason.equals(terminal.get("reason").getAsString())
                    && context.computeOnClient(client -> countItem(client, "lava_bucket") == 1)
                    && "air".equals(block(server, feet)), "unsafe bucket use: " + ended(terminal));
            }
        }
        server.runCommand("setblock " + mould.getX() + " " + Y + " " + mould.getZ() + " air");
        context.waitTicks(8);
        System.out.println("MINEBOT_POUR PASS pourDestination");
    }

    private static void pourAtFeet(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        fullHotbar(context, server);
        BlockPos feet = new BlockPos(X + 3, Y, Z + 4);
        context.waitFor(client -> client.player.blockPosition().equals(feet) && client.player.onGround(), 100);
        JsonObject use = params("item", "water_bucket");
        use.addProperty("mode", "once");
        use.add("look_at", xyz(net.minecraft.world.phys.Vec3.atBottomCenterOf(feet)));
        JsonObject terminal = body.command("useItem", use, 60);
        settle(context, () -> "water".equals(block(server, feet)));
        check("completed".equals(terminal.get("status").getAsString()) && "water".equals(block(server, feet))
            && context.computeOnClient(client -> countItem(client, "water_bucket") == 0), "pour at feet: " + terminal);
    }

    private static void flintLightsTheCellAbove(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos cell = new BlockPos(X + 3, Y, Z + 6);
        fullHotbar(context, server);
        use(context, body, "flint_and_steel", cell.getX() + 0.5, Y - 0.01, cell.getZ() + 0.5);
        settle(context, () -> "fire".equals(block(server, cell)));
        check("fire".equals(block(server, cell)), "the cell above the floor is " + block(server, cell));
    }

    /** The named exit was dry when chosen, then
     * the lava flowed into it, and leaveLava walked the player to its own
     * cell until the deadline. Given an exit that is lava now, it still gets
     * out onto dry ground. */
    private static void leavesLavaWhenTheNamedExitTurnedToLava(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 11, pz = Z + 9;
        server.runCommand("clear @p");
        server.runCommand("effect give @p minecraft:instant_health 1 10 true");
        server.runCommand(fill(px - 1, Y - 1, pz - 1, px + 1, Y - 1, pz + 1, "lava"));
        server.runCommand("tp @p " + px + ".5 " + (Y - 1) + " " + pz + ".5");
        context.waitFor(client -> client.player.isInLava(), 200);
        JsonArray stale = new JsonArray();
        stale.add(px + 1);
        stale.add(Y - 1);
        stale.add(pz);
        JsonObject leave = new JsonObject();
        leave.add("target", stale);
        JsonObject terminal = body.command("leaveLava", leave, 100);
        check("completed".equals(terminal.get("status").getAsString()), "leaveLava to a cell turned lava ended " + terminal);
        float health = context.computeOnClient(client -> client.player.getHealth());
        boolean stillInLava = context.computeOnClient(client -> client.player.isInLava());
        check(health > 0 && !stillInLava, "leaveLava to a cell turned lava ended with health " + health
            + (stillInLava ? ", still in lava" : ""));
        server.runCommand(fill(px - 1, Y - 1, pz - 1, px + 1, Y - 1, pz + 1, "stone"));
        context.waitFor(client -> !client.player.isOnFire(), 400);
        server.runCommand("effect give @p minecraft:instant_health 1 10 true");
    }

    /** The selected water cell is flowing; stepping into it clears the Body's fire. */
    private static void burningBodyStepsIntoFlowingWater(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 5, pz = Z + 7;
        try {
            arena(server);
            server.runCommand("clear @p");
            // The Body stands dry on a platform a block above the water. The source sits far enough
            // from the arena's edge that the water spreads both ways, not only toward the drop there.
            server.runCommand(fill(px - 1, Y, pz - 1, px + 1, Y, pz + 1, "stone"));
            server.runCommand("setblock " + (px + 4) + " " + Y + " " + pz + " minecraft:water");
            server.runCommand("tp @p " + px + ".5 " + (Y + 1) + " " + pz + ".5");
            java.util.function.Predicate<net.minecraft.client.Minecraft> ready = client -> client.player.onGround()
                && client.level.getFluidState(new BlockPos(px + 3, Y, pz)).is(net.minecraft.tags.FluidTags.WATER)
                && !client.level.getFluidState(new BlockPos(px + 3, Y, pz)).isSource();
            for (int i = 0; i < 200 && !context.computeOnClient(ready::test); i++) context.waitTick();
            check(context.computeOnClient(ready::test), "the water did not flow beside the Body: " + context.computeOnClient(client -> {
                StringBuilder row = new StringBuilder("on_ground=" + client.player.onGround() + " at " + client.player.blockPosition());
                for (int x = px; x <= px + 6; x++) row.append(" ").append(x).append("=").append(client.level.getBlockState(new BlockPos(x, Y, pz)));
                return row.toString();
            }));
            server.runCommand("effect clear @p minecraft:fire_resistance");
            server.computeOnServer(s -> {
                s.getPlayerList().getPlayers().getFirst().setRemainingFireTicks(160);
                return null;
            });
            context.waitFor(client -> client.player.isOnFire(), 80);
            JsonObject state = body.state();
            // The client is not sent the fire's remaining time: no number rather than a false 0.
            check(state.get("on_fire").getAsBoolean() && (!state.has("fire_ticks") || state.get("fire_ticks").getAsInt() > 0),
                "burning state did not say on fire, or said a fire time it does not know: " + state);
            check(!state.get("fire_resistant").getAsBoolean() && state.getAsJsonArray("standing_on") != null,
                "the burning player on dry ground did not report its resistance and footing: " + state);
            JsonArray water = state.getAsJsonArray("water_to_step_into");
            check(water != null, "nearest flowing water was not offered: " + state.get("water_to_step_into"));
            BlockPos waterAt = new BlockPos(water.get(0).getAsInt(), water.get(1).getAsInt(), water.get(2).getAsInt());
            boolean flowing = context.computeOnClient(client -> client.level.getFluidState(waterAt).is(net.minecraft.tags.FluidTags.WATER)
                && !client.level.getFluidState(waterAt).isSource());
            check(flowing && waterAt.getX() > px, "offered water was not a reachable flowing cell: " + waterAt);
            JsonObject step = new JsonObject();
            step.add("target", water);
            JsonObject terminal = body.command("stepTo", step, 100);
            context.waitFor(client -> !client.player.isOnFire(), 40);
            check("completed".equals(terminal.get("status").getAsString())
                && !context.computeOnClient(client -> client.player.isOnFire()),
                "step into flowing water did not end the fire: " + terminal);
        } finally {
            server.runCommand(fill(px - 1, Y, pz - 1, px + 6, Y + 2, pz + 1, "air"));
            arena(server);
        }
    }

    /**
     * Lava with a hole beside it runs only toward the hole (the game's spread): a Body standing on its other side
     * is in no hurting place, as the lava comes and after it has settled.
     */
    private static void lavaRunsTowardTheHoleNotTheBody(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 10, pz = Z + 1;
        BlockPos lava = new BlockPos(px + 1, Y, pz), feet = new BlockPos(px, Y, pz);
        try {
            server.runCommand("clear @p");
            server.runCommand(fill(px - 3, Y - 2, pz - 3, px + 3, Y - 1, pz + 3, "stone"));
            server.runCommand(fill(px - 3, Y, pz - 3, px + 3, Y + 2, pz + 3, "air"));
            server.runCommand("setblock " + (px + 2) + " " + (Y - 1) + " " + pz + " minecraft:air");
            server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
            context.waitFor(client -> client.player.blockPosition().equals(feet) && client.player.onGround(), 400);
            server.runCommand("setblock " + lava.getX() + " " + Y + " " + pz + " minecraft:lava");
            context.waitFor(client -> client.level.getFluidState(lava).is(net.minecraft.tags.FluidTags.LAVA), 100);
            JsonObject coming = body.state();
            check(coming.get("hurting_place").isJsonNull(), "lava that runs into the hole was said to reach the Body: " + coming.get("hurting_place"));
            context.waitTicks(80);
            boolean dry = context.computeOnClient(client -> client.level.getFluidState(feet).isEmpty());
            JsonObject settled = body.state();
            check(dry, "the game sent the lava into the Body's cell after all");
            check(settled.get("hurting_place").isJsonNull(), "settled lava was said to reach the Body: " + settled.get("hurting_place"));
        } finally {
            arena(server);
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        }
    }

    /** Under water and short of air, the Body's cell counts drowning among what takes its health before the air is gone. */
    private static void drowningCountsBeforeTheAirIsGone(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X - 3, pz = Z + 9;
        try {
            server.runCommand("clear @p");
            server.runCommand(fill(px - 2, Y - 1, pz - 2, px + 2, Y + 5, pz + 2, "glass hollow"));
            server.runCommand(fill(px - 1, Y, pz - 1, px + 1, Y + 4, pz + 1, "water"));
            server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
            context.waitFor(client -> client.player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER), 200);
            JsonObject full = body.state().getAsJsonObject("exposure_here");
            check(!full.toString().contains("drowning"), "a dive on full air was said to drown: " + full);
            context.waitFor(client -> client.player.getAirSupply() < 140, 400);
            JsonObject low = body.state().getAsJsonObject("exposure_here");
            JsonObject drowning = null;
            for (var source : low.getAsJsonArray("sources")) {
                if ("drowning".equals(source.getAsJsonObject().get("name").getAsString())) drowning = source.getAsJsonObject();
            }
            check(drowning != null && "place".equals(drowning.get("way").getAsString())
                && drowning.get("earliest_s").getAsDouble() <= 8.5, "low air under water did not count drowning: " + low);
        } finally {
            arena(server);
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        }
    }

    /**
     * A use is for the block the ray meets: with a wall in front of the block it is for, nothing is clicked and
     * it says obstructed, naming the wall; with the wall gone it goes off, and the other half of a bed is the bed.
     */
    private static void useMeetsTheBlockItIsFor(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos target = new BlockPos(X + 6, Y, Z + 4);
        try {
            fullHotbar(context, server);
            server.runCommand("setblock " + target.getX() + " " + Y + " " + target.getZ() + " minecraft:note_block");
            server.runCommand(fill(X + 5, Y, Z + 4, X + 5, Y + 1, Z + 4, "stone"));
            JsonObject blocked = useOn(context, body, target, net.minecraft.world.phys.Vec3.atCenterOf(target));
            JsonObject hit = blocked.has("use_hit") ? blocked.getAsJsonObject("use_hit") : new JsonObject();
            check("failed".equals(blocked.get("status").getAsString()) && "obstructed".equals(blocked.get("reason").getAsString())
                && hit.has("pos") && hit.get("pos").isJsonArray() && hit.getAsJsonArray("pos").get(0).getAsInt() == X + 5,
                "a use through a wall: " + blocked);
            server.runCommand(fill(X + 5, Y, Z + 4, X + 5, Y + 1, Z + 4, "air"));
            JsonObject clear = useOn(context, body, target, net.minecraft.world.phys.Vec3.atCenterOf(target));
            check("completed".equals(clear.get("status").getAsString()), "a use with a clear line: " + clear);
            server.runCommand("setblock " + target.getX() + " " + Y + " " + target.getZ() + " minecraft:red_bed[facing=east,part=foot]");
            server.runCommand("setblock " + (target.getX() + 1) + " " + Y + " " + target.getZ() + " minecraft:red_bed[facing=east,part=head]");
            JsonObject bed = useOn(context, body, target.east(), new net.minecraft.world.phys.Vec3(target.getX() + 0.5, Y + 0.3, target.getZ() + 0.5));
            check("completed".equals(bed.get("status").getAsString()), "a use on a bed's head met at its foot: " + bed);
        } finally {
            arena(server);
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        }
    }

    private static JsonObject useOn(ClientGameTestContext context, BodyIpc body, BlockPos target, net.minecraft.world.phys.Vec3 aim) {
        JsonObject look = new JsonObject();
        look.add("target", xyz(aim));
        body.primitive("lookAt", look);
        context.waitTicks(2);
        JsonObject use = params("item", "stone_sword");
        use.addProperty("mode", "once");
        use.addProperty("ticks", 1);
        use.add("use_target", xyz(target));
        JsonObject terminal = body.command("useItem", use, 200);
        context.waitTicks(10);
        return terminal;
    }

    /** The roof, the ceiling of this room and the floor actually underfoot are three different blocks. */
    private static void terrainCeiling(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("setblock 3 123 4 stone");
        context.waitFor(client -> client.level.getBlockState(new BlockPos(3, 123, 4)).blocksMotion(), 100);
        JsonObject cave = body.state().getAsJsonObject("surface");
        check("blocked".equals(cave.get("sky").getAsString()) && cave.get("blocked_y").getAsInt() == 123
            && cave.has("ground_sides") && !cave.has("ceiling_y"), "overworld cave " + cave);
        String nether = "execute in minecraft:the_nether run ";
        server.runCommand(nether + "forceload add -8 -8 15 15");
        context.waitTicks(30);
        server.runCommand(nether + "fill -6 127 -6 13 127 13 bedrock");
        server.runCommand(nether + "fill 1 119 1 9 126 5 netherrack");
        server.runCommand(nether + "fill 1 120 1 9 122 5 air");
        server.runCommand(nether + "setblock 4 120 3 stone");
        server.runCommand(nether + "setblock 5 118 3 basalt");
        server.runCommand(nether + "setblock 5 119 3 air");
        server.runCommand(nether + "setblock 7 119 3 lava");
        server.runCommand(nether + "tp @p 3.5 120 3.5");
        context.waitFor(client -> client.level.dimension().identifier().toString().equals("minecraft:the_nether")
            && client.player.onGround() && client.player.blockPosition().equals(new BlockPos(3, 120, 3)), 400);
        JsonObject under = body.state().getAsJsonObject("surface");
        JsonObject query = new JsonObject();
        JsonArray columns = new JsonArray();
        for (int x : new int[] {3, 4, 5, 7}) {
            JsonArray xz = new JsonArray();
            xz.add(x); xz.add(3);
            columns.add(xz);
        }
        query.add("columns", columns);
        JsonObject env = body.worldRead("environment", query).getAsJsonObject("data");
        JsonArray samples = env.getAsJsonArray("samples");
        System.out.println("MINEBOT_TERRAIN under " + under + " samples " + samples);
        JsonObject ascent = body.command("ascend", new JsonObject(), 1200);
        System.out.println("MINEBOT_TERRAIN ascend " + ascent.get("reason"));
        check(under.equals(env.get("surface")) && !under.has("ground_y") && !under.has("height_from_ground")
            && !under.has("ground_sides") && under.get("has_ceiling").getAsBoolean()
            && under.get("support_y").getAsInt() == 119 && under.get("ceiling_y").getAsInt() == 123
            && under.get("unbreakable_y").getAsInt() == 127, "room under roof " + under);
        JsonObject here = samples.get(0).getAsJsonObject(), wall = samples.get(1).getAsJsonObject();
        JsonObject lower = samples.get(2).getAsJsonObject(), lava = samples.get(3).getAsJsonObject();
        check(here.get("standable").getAsBoolean() && here.getAsJsonArray("surface_pos").get(1).getAsInt() == 120
            && !here.has("canopy_height") && !wall.has("surface_pos") && !wall.get("standable").getAsBoolean()
            && "minecraft:stone".equals(wall.get("blocked_by").getAsString())
            && lower.getAsJsonArray("surface_pos").get(1).getAsInt() == 119
            && "minecraft:basalt".equals(lower.get("surface_block").getAsString())
            && !lava.get("standable").getAsBoolean() && !lava.get("water").getAsBoolean(), "columns " + samples);
        check("surface_above_ceiling".equals(ascent.get("reason").getAsString()), "roof goal " + ascent);
        server.runCommand(nether + "tp @p 3.5 128 3.5");
        context.waitFor(client -> client.player.getY() >= 128 && client.player.onGround(), 200);
        JsonObject top = body.command("ascend", new JsonObject(), 300);
        JsonObject atop = body.state().getAsJsonObject("surface");
        System.out.println("MINEBOT_TERRAIN atop " + atop + " " + top.get("reason"));
        check(!atop.has("ceiling_y") && !atop.has("unbreakable_y") && atop.get("support_y").getAsInt() == 127
            && "surface_reached".equals(top.get("reason").getAsString()), "standing on roof " + atop + " " + top);
        // A real opening one step up is still a valid surface in the same dimension.
        server.runCommand(nether + "fill 4 121 3 4 127 3 air");
        server.runCommand(nether + "tp @p 3.5 120 3.5");
        context.waitFor(client -> client.player.blockPosition().equals(new BlockPos(3, 120, 3))
            && client.player.onGround() && client.level.getBlockState(new BlockPos(4, 127, 3)).isAir(), 200);
        JsonObject exit = body.command("ascend", new JsonObject(), 600);
        System.out.println("MINEBOT_TERRAIN opening " + exit.get("reason"));
        check("surface_reached".equals(exit.get("reason").getAsString())
            && context.computeOnClient(client -> client.player.blockPosition().equals(new BlockPos(4, 121, 3))),
            "missed reachable opening " + exit);
        String end = "execute in minecraft:the_end run ";
        server.runCommand(end + "forceload add 0 0 10 10");
        context.waitTicks(30);
        server.runCommand(end + "fill 1 119 1 7 119 7 end_stone");
        server.runCommand(end + "tp @p 3.5 120 3.5");
        context.waitFor(client -> client.level.dimension().identifier().toString().equals("minecraft:the_end")
            && client.player.onGround() && client.player.blockPosition().equals(new BlockPos(3, 120, 3)), 400);
        JsonObject island = body.state().getAsJsonObject("surface");
        System.out.println("MINEBOT_TERRAIN End " + island);
        check(!island.has("ceiling_y") && island.get("ground_y").getAsInt() == 120, "End island " + island);
    }

    /** Opening a diagonal gap can expose a channel without scheduling the settled lava.
     * Walk into the forecast, then actually start the same flow. */
    private static void settledLavaChannel(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos stand = new BlockPos(0, 100, 0);
        BlockPos flow = new BlockPos(0, 105, -1);
        server.runCommand("fill -4 98 -6 4 109 7 stone");
        server.runCommand("fill 0 100 0 0 101 6 air");
        server.runCommand("fill 0 101 -1 0 102 0 air");
        server.runCommand("fill 0 102 -2 0 103 -1 air");
        server.runCommand("fill 0 105 -2 0 105 -1 air");
        server.runCommand("fill 1 104 -1 1 105 -1 air");
        server.runCommand("setblock 0 106 -1 air");
        server.runCommand("setblock -1 106 -1 lava");
        standAt(context, server, stand.south(3));
        context.waitTicks(240);
        server.runCommand("setblock 0 104 -2 air");
        context.waitFor(client -> client.level.getBlockState(flow.north().below()).isAir(), 80);
        var walk = body.terminal(body.startNear(0, 100, 0, 0, 120), 180, () -> {});
        check("completed".equals(walk.get("status").getAsString()) && feet(context).equals(stand),
            "could not enter the dry channel " + walk);
        context.waitTicks(260);
        var dry = body.state();
        var place = dry.getAsJsonObject("hurting_place");
        check(feet(context).equals(stand) && lastInstinct(dry) == null && place != null && !place.get("inside").getAsBoolean()
            && !place.get("imminent").getAsBoolean() && place.get("lava_flow_in_ticks").getAsInt() == 210,
            "the dry stand was abandoned or reported as harmful " + place);
        server.runOnServer(s -> {
            var level = s.overworld();
            level.scheduleTick(flow, level.getFluidState(flow).getType(), 1);
        });
        context.waitFor(client -> !client.player.blockPosition().equals(stand), 260);
        check(context.computeOnClient(client -> client.level.getFluidState(stand.above()).isEmpty()
            && client.player.getHealth() == 20), "did not move before contact");
        context.waitFor(client -> client.level.getFluidState(stand.above()).is(net.minecraft.tags.FluidTags.LAVA), 200);
        // Follow the spill past the initial stand. A centre just across the
        // boundary can still leave the player's back in the first lava cell.
        context.waitFor(client -> client.level.getFluidState(stand.south()).is(net.minecraft.tags.FluidTags.LAVA), 160);
        context.waitTicks(120);
        check(context.computeOnClient(client -> client.player.getHealth() == 20 && !client.player.isInLava()
            && !client.player.isOnFire() && client.player.getY() == stand.getY()),
            "the flow caught the player at " + feet(context));
        System.out.println("FLOW PASS dry=" + place + " escaped to " + feet(context));
    }

    /** Lava beside a Body's stand in the Nether reaches its feet cell on the faster dimension tick spacing. */
    private static void lavaFlowTowardANetherStandIsReported(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 3, pz = Z + 3;
        server.runCommand("clear @p");
        // Loaded first: a fill into an unloaded Nether chunk does nothing.
        server.runCommand("execute in minecraft:the_nether run forceload add " + (px - 2) + " " + (pz - 2) + " " + (px + 2) + " " + (pz + 2));
        server.runCommand("execute in minecraft:the_nether run fill " + (px - 2) + " " + (Y - 1) + " " + (pz - 2)
            + " " + (px + 2) + " " + (Y - 1) + " " + (pz + 2) + " minecraft:stone");
        // Room to stand: at this height the Nether is netherrack, and the Body suffocated in it.
        server.runCommand("execute in minecraft:the_nether run fill " + (px - 2) + " " + Y + " " + (pz - 2)
            + " " + (px + 2) + " " + (Y + 2) + " " + (pz + 2) + " minecraft:air");
        server.runCommand("execute in minecraft:the_nether run tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.level.dimension().identifier().toString().equals("minecraft:the_nether")
            && client.player.onGround(), 200);
        // The opening in a tunnel may contain a freshly placed light.
        server.runCommand("execute in minecraft:the_nether run setblock " + px + " " + Y + " " + pz + " minecraft:torch");
        context.waitFor(client -> client.level.getBlockState(new BlockPos(px, Y, pz)).is(net.minecraft.world.level.block.Blocks.TORCH), 100);
        server.runCommand("execute in minecraft:the_nether run setblock " + (px + 1) + " " + Y + " " + pz + " minecraft:lava");
        context.waitFor(client -> client.level.getFluidState(new BlockPos(px + 1, Y, pz)).is(net.minecraft.tags.FluidTags.LAVA), 100);
        JsonObject state = body.state();
        JsonElement rawPlace = state.get("hurting_place");
        JsonObject place = rawPlace != null && rawPlace.isJsonObject() ? rawPlace.getAsJsonObject() : null;
        check(place != null && place.has("lava_flow_in_ticks"), "lava flow into the Nether path cell was not reported: " + state);
        check(place.get("lava_flow_in_ticks").getAsInt() <= 10,
            "Nether lava flow ignored the dimension tick spacing: " + place);
        server.runCommand("execute in minecraft:overworld run tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        context.waitFor(client -> client.level.dimension().identifier().toString().equals("minecraft:overworld"), 200);
        server.runCommand("execute in minecraft:the_nether run fill " + (px - 2) + " " + (Y - 1) + " " + (pz - 2)
            + " " + (px + 2) + " " + (Y + 2) + " " + (pz + 2) + " minecraft:air");
        arena(server);
    }

    /** The Body burned to death in lava while every
     * frame offered only staying. The state says it is in lava and names the
     * dry cell to step out onto; leaveLava gets the player out alive. (A
     * Baritone walk there, as move_to does, failed at once: no path starts in
     * lava.) */
    private static void leavesLavaOntoTheReportedExit(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 11, pz = Z + 9;
        server.runCommand("clear @p");
        server.runCommand(fill(px - 1, Y - 1, pz - 1, px + 1, Y - 1, pz + 1, "lava"));
        server.runCommand("tp @p " + px + ".5 " + (Y - 1) + " " + pz + ".5");
        context.waitFor(client -> client.player.isInLava(), 200);
        JsonObject inLava = body.state();
        check(inLava.has("in_lava") && inLava.get("in_lava").getAsBoolean(), "in lava, the state said " + inLava.get("in_lava"));
        check(inLava.has("lava_exit") && inLava.get("lava_exit").isJsonArray(), "in lava, no exit was named: " + inLava.get("lava_exit"));
        JsonArray exit = inLava.getAsJsonArray("lava_exit");
        int ex = exit.get(0).getAsInt(), ey = exit.get(1).getAsInt(), ez = exit.get(2).getAsInt();
        check(ey == Y && Math.max(Math.abs(ex - px), Math.abs(ez - pz)) == 2,
            "the exit " + exit + " is not on the rim around " + px + "," + (Y - 1) + "," + pz);
        JsonObject leave = new JsonObject();
        leave.add("target", exit);
        JsonObject terminal = body.command("leaveLava", leave, 100);
        check("completed".equals(terminal.get("status").getAsString()), "leaveLava ended " + terminal);
        float health = context.computeOnClient(client -> client.player.getHealth());
        boolean stillInLava = context.computeOnClient(client -> client.player.isInLava());
        check(health > 0 && !stillInLava, "leaveLava ended with health " + health
            + (stillInLava ? ", still in lava" : ""));
        JsonObject out = body.state();
        check(!out.get("in_lava").getAsBoolean() && out.get("lava_exit").isJsonNull(),
            "out of the lava, the state still said in_lava " + out.get("in_lava") + ", exit " + out.get("lava_exit"));
        check(out.get("on_fire").getAsBoolean(), "just out of the lava the state did not say on fire");
        // put_out_fire: the water bucket poured through the top face of the
        // block the state says the player stands on, as use_on_block aims it.
        check(out.get("standing_on").isJsonArray(), "burning on the ground, the state named no block stood on");
        JsonArray on = out.getAsJsonArray("standing_on");
        BlockPos cell = new BlockPos(on.get(0).getAsInt(), on.get(1).getAsInt() + 1, on.get(2).getAsInt());
        server.runCommand("give @p minecraft:water_bucket");
        context.waitFor(client -> countItem(client, "water_bucket") == 1, 100);
        use(context, body, "water_bucket", cell.getX() + 0.5, cell.getY() - 0.01, cell.getZ() + 0.5);
        settle(context, () -> !context.computeOnClient(client -> client.player.isOnFire()));
        check(!context.computeOnClient(client -> client.player.isOnFire()), "the poured water did not put the fire out; "
            + cell + " is " + block(server, cell));
    }

    /** Report the position of exposed ore and omit ore sealed in stone. */
    private static void exposedOreFacts(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        try {
            server.runCommand("setblock " + (X + 3) + " " + Y + " " + (Z + 4) + " minecraft:coal_ore");
            server.runCommand(fill(X + 7, Y, Z + 2, X + 9, Y + 2, Z + 4, "stone"));
            server.runCommand("setblock " + (X + 8) + " " + (Y + 1) + " " + (Z + 3) + " minecraft:iron_ore");
            server.runCommand("tp @p " + (X + 1) + ".5 " + Y + " " + (Z + 1) + ".5");
            context.waitFor(client -> client.player.onGround()
                && "coal_ore".equals(BuiltInRegistries.BLOCK.getKey(client.level.getBlockState(new BlockPos(X + 3, Y, Z + 4)).getBlock()).getPath())
                && "iron_ore".equals(BuiltInRegistries.BLOCK.getKey(client.level.getBlockState(new BlockPos(X + 8, Y + 1, Z + 3)).getBlock()).getPath()), 200);
            JsonObject state = body.state();
            check(state.has("exposed_ores") && state.get("exposed_ores").isJsonArray(), "no exposed_ores list: " + state.get("exposed_ores"));
            JsonArray ores = state.getAsJsonArray("exposed_ores");
            check(ores.size() == 1, "expected only the open coal_ore, got " + ores);
            JsonObject coal = ores.get(0).getAsJsonObject();
            check("coal_ore".equals(coal.get("block").getAsString()), "ore was " + coal);
            JsonArray pos = coal.getAsJsonArray("pos");
            check(pos.get(0).getAsInt() == X + 3 && pos.get(1).getAsInt() == Y && pos.get(2).getAsInt() == Z + 4, "ore pos was " + coal);
            check(coal.get("dist").getAsDouble() > 2.0 && coal.get("dist").getAsDouble() < 6.0, "ore dist was " + coal);
        } finally {
            server.runCommand(fill(X + 3, Y, Z + 4, X + 3, Y, Z + 4, "air"));
            server.runCommand(fill(X + 7, Y, Z + 2, X + 9, Y + 2, Z + 4, "air"));
        }
    }

    /** The place that keeps taking health is said as a place (hurt_here), and
     * it is gone once the Body stands elsewhere. */
    private static void hurtHere(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        arena(server);
        int cx = X + 3, cz = Z + 4;
        try {
            server.runCommand("gamemode survival @p");
            server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
            server.runCommand("tp @p " + cx + ".5 " + Y + " " + cz + ".5");
            context.waitFor(client -> client.player.onGround() && client.level.getEntitiesOfClass(
                net.minecraft.world.entity.AreaEffectCloud.class, client.player.getBoundingBox().inflate(8)).isEmpty(), 200);
            JsonObject before = body.state();
            check(before.get("hurt_here").isJsonNull(), "before any hurt, hurt_here was " + before.get("hurt_here"));
            // Walled in: left free, the Body steps out of the cloud by itself.
            server.runCommand(fill(cx - 1, Y, cz - 1, cx + 1, Y + 1, cz + 1, "glass"));
            server.runCommand(fill(cx, Y, cz, cx, Y + 1, cz, "air"));
            server.runCommand("summon minecraft:area_effect_cloud " + cx + ".5 " + Y + " " + cz + ".5"
                + " {custom_particle:{type:\"minecraft:dragon_breath\"},Radius:2.0f,RadiusPerTick:0.02f,Duration:1200,WaitTime:0,ReapplicationDelay:20,potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
            context.waitTicks(50);
            JsonObject hurt = body.state();
            System.out.println("MINEBOT_HURT in cloud: hurt_here " + hurt.get("hurt_here") + " hurting_place " + hurt.get("hurting_place") + " health " + hurt.get("health"));
            check(hurt.get("hurt_here").isJsonObject() && hurt.getAsJsonObject("hurt_here").get("times").getAsInt() >= 1,
                "standing in the cloud, hurt_here was " + hurt.get("hurt_here"));
            server.runCommand("effect give @p minecraft:instant_health 1 3");
            server.runCommand("tp @p " + (cx - 9) + ".5 " + Y + " " + cz + ".5");
            context.waitTicks(5);
            JsonObject away = body.state();
            System.out.println("MINEBOT_HURT away: hurt_here " + away.get("hurt_here") + " health " + away.get("health"));
            check(away.get("hurt_here").isJsonNull(), "standing elsewhere, hurt_here was " + away.get("hurt_here"));
            System.out.println("MINEBOT_HURT PASS hurtHere");
        } finally {
            server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
            server.runCommand("effect give @p minecraft:instant_health 1 3");
            arena(server);
        }
    }

    /** Prefer the cloud containing the player over a closer centre below the feet. */
    private static void cloudAroundOverNearest(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = Z + 4;
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("tp @p " + (cx + 1.5) + " " + Y + " " + (cz + 0.5));
        String cloud = " {custom_particle:{type:\"minecraft:dragon_breath\"},Radius:3.0f,Duration:1200,WaitTime:0}";
        server.runCommand("summon minecraft:area_effect_cloud " + cx + " " + Y + " " + (cz + 0.5) + cloud);
        server.runCommand("summon minecraft:area_effect_cloud " + (cx + 1.5) + " " + (Y - 1.6) + " " + (cz + 0.5) + cloud);
        context.waitFor(client -> client.level.getEntitiesOfClass(net.minecraft.world.entity.AreaEffectCloud.class,
            client.player.getBoundingBox().inflate(8)).size() == 2, 200);
        JsonObject state = body.state();
        server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
        // Standing in the upper cloud: in a place that takes health; one block
        // up neither cloud reaches the Body.
        JsonObject fact = state.getAsJsonObject("hurting_place");
        check(fact != null && fact.get("inside").getAsBoolean() && fact.get("rise_clears").getAsBoolean(),
            "the place around the Body was not said: " + fact);
        System.out.println("MINEBOT_END PASS cloudAroundOverNearest " + fact);
    }

    /** A step that ends under a cloud other than the one around the Body is said to. */
    private static void stepIntoAnotherCloud(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("kill @e[type=!player]");
        arena(server);
        server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        context.waitFor(client -> client.player.onGround(), 200);
        String cloud = " {custom_particle:{type:\"minecraft:dragon_breath\"},Radius:1.5f,Duration:1200,WaitTime:0}";
        // One cloud around the Body, so steps are wanted.
        server.runCommand("summon minecraft:area_effect_cloud " + (X + 3.5) + " " + Y + " " + (Z + 4.5) + cloud);
        context.waitFor(client -> client.level.getEntitiesOfClass(net.minecraft.world.entity.AreaEffectCloud.class,
            client.player.getBoundingBox().inflate(8)).size() == 1, 200);
        JsonArray before = body.state().getAsJsonArray("steps");
        check(before != null && before.size() >= 2, "too few steps to test: " + before);
        JsonObject target = null;
        for (var element : before) {
            JsonObject step = element.getAsJsonObject();
            check(!step.get("hurts").getAsBoolean() || step.get("cells").getAsInt() <= 2,
                "a step ending well outside the only cloud said hurts: " + step);
            if (target == null && step.get("cells").getAsInt() >= 3) target = step;
        }
        check(target != null, "no step of three cells: " + before);
        JsonArray to = target.getAsJsonArray("to");
        server.runCommand("summon minecraft:area_effect_cloud " + (to.get(0).getAsInt() + 0.5) + " " + to.get(1).getAsInt()
            + " " + (to.get(2).getAsInt() + 0.5) + cloud);
        context.waitFor(client -> client.level.getEntitiesOfClass(net.minecraft.world.entity.AreaEffectCloud.class,
            client.player.getBoundingBox().inflate(8)).size() == 2, 200);
        JsonObject state = body.state();
        server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
        String direction = target.get("direction").getAsString();
        JsonObject again = null;
        for (var element : state.getAsJsonArray("steps"))
            if (direction.equals(element.getAsJsonObject().get("direction").getAsString())) again = element.getAsJsonObject();
        check(again != null && again.get("hurts").getAsBoolean(), "the step into the second cloud was not said: " + again);
        int withRadius = 0;
        for (var element : state.getAsJsonArray("entities")) {
            JsonObject entity = element.getAsJsonObject();
            if ("area_effect_cloud".equals(entity.get("type").getAsString()) && entity.has("radius")) withRadius++;
        }
        check(withRadius == 2, "clouds listed with their radius: " + withRadius);
        System.out.println("MINEBOT_END PASS stepIntoAnotherCloud " + direction + " " + again);
    }

    private static void harmfulCloudFacts(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int cx = X + 3, cz = Z + 4;
        try {
            server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
            context.waitFor(client -> client.level.getEntitiesOfClass(net.minecraft.world.entity.AreaEffectCloud.class,
                client.player.getBoundingBox().inflate(8)).isEmpty(), 200);
            JsonObject absent = body.state();
            check(absent.has("hurting_place") && absent.get("hurting_place").isJsonNull(), "without a cloud, the fact was " + absent);
            server.runCommand("summon minecraft:area_effect_cloud " + cx + " " + Y + " " + cz
                + " {custom_particle:{type:\"minecraft:dragon_breath\"},Radius:3.0f,Duration:1200,WaitTime:0,ReapplicationDelay:10,potion_contents:{custom_effects:[{id:\"minecraft:instant_damage\",amplifier:0b,duration:1}]}}");
            context.waitFor(client -> !client.level.getEntitiesOfClass(net.minecraft.world.entity.AreaEffectCloud.class,
                client.player.getBoundingBox().inflate(8)).isEmpty(), 200);
            JsonObject inCloud = body.state();
            check(inCloud.has("hurting_place") && inCloud.getAsJsonObject("hurting_place").get("inside").getAsBoolean(),
                "inside the cloud, the state did not say inside: " + inCloud);
            double radius = -1;
            for (var element : inCloud.getAsJsonArray("entities")) {
                JsonObject entity = element.getAsJsonObject();
                if ("area_effect_cloud".equals(entity.get("type").getAsString()) && entity.has("radius")) radius = entity.get("radius").getAsDouble();
            }
            check(Math.abs(radius - 3.0) < 0.01, "cloud radius seen was " + radius);
            JsonObject terminal = body.awaitCommand(body.startObjective("away:" + cx + ":" + Y + ":" + cz + ":5", 800), 840);
            check("completed".equals(terminal.get("status").getAsString()), "move_away objective ended " + terminal);
            double distance = context.computeOnClient(client -> {
                double dx = client.player.getX() - cx, dz0 = client.player.getZ() - cz;
                return Math.sqrt(dx * dx + dz0 * dz0);
            });
            check(distance >= 5.0, "the Body stopped only " + distance + " blocks from the cloud");
            JsonObject out = body.state();
            check(out.get("hurting_place").isJsonNull() || !out.getAsJsonObject("hurting_place").get("inside").getAsBoolean(),
                "after moving away, the cloud still said inside: " + out);
        } finally {
            server.runCommand("kill @e[type=minecraft:area_effect_cloud]");
            arena(server);
            server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        }
    }

    /** A calm zombified piglin or enderman is no threat to fight back against;
     * a zombie is. (Easy for the summons, NoAI so none of them moves.) */
    private static void calmNeutralMobsAreNotHostile(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty easy");
        String[] types = {"zombified_piglin", "enderman", "zombie"};
        for (int i = 0; i < types.length; i++) {
            server.runCommand("summon minecraft:" + types[i] + " " + (X + 1 + 2 * i) + " " + Y + " " + (Z + 10)
                + " {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
        }
        context.waitFor(client -> client.level.getEntities(client.player, client.player.getBoundingBox().inflate(32),
            entity -> entity instanceof net.minecraft.world.entity.Mob).size() >= types.length, 200);
        java.util.Map<String, Boolean> hostile = new java.util.HashMap<>();
        for (var entity : body.state().getAsJsonArray("entities")) {
            JsonObject observed = entity.getAsJsonObject();
            hostile.put(observed.get("type").getAsString(), observed.get("hostile").getAsBoolean());
        }
        server.runCommand("kill @e[type=!player]");
        server.runCommand("difficulty peaceful");
        check(Boolean.FALSE.equals(hostile.get("zombified_piglin")) && Boolean.FALSE.equals(hostile.get("enderman"))
            && Boolean.TRUE.equals(hostile.get("zombie")), "hostile flags: " + hostile);
    }

    /** Engage swung the diamond pickaxe in
     * hand at magma cubes while an iron sword sat in the inventory. */
    private static void engageDrawsTheBestWeapon(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        fullHotbar(context, server);  // pickaxe in slot 0, a stone sword in slot 1
        server.runCommand("item replace entity @p inventory.0 with minecraft:iron_sword");
        context.waitFor(client -> countItem(client, "iron_sword") == 1, 200);
        body.primitive("selectItem", params("item", "diamond_pickaxe"));
        server.runCommand("difficulty easy");
        server.runCommand("summon minecraft:zombie " + (X + 3) + ".5 " + Y + " " + (Z + 6) + ".5"
            + " {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
        context.waitFor(client -> !client.level.getEntities(client.player, client.player.getBoundingBox().inflate(16),
            entity -> entity.getType() == net.minecraft.world.entity.EntityType.ZOMBIE).isEmpty(), 200);
        JsonObject terminal = body.command("engageEntity", params("target_type", "zombie"), 600);
        String held = context.computeOnClient(client -> path(client.player.getMainHandItem()));
        server.runCommand("kill @e[type=!player]");
        server.runCommand("difficulty peaceful");
        check("iron_sword".equals(held), "engage ended " + terminal + " holding " + held + "; " + inventory(context));
    }

    /** A smelt cancelled mid-transfer
     * left a container screen open. For many minutes every craft then ended
     * menu_busy and every draw from the main inventory
     * inventory_menu_unavailable, until the Agent gave up. */
    private static void aLeftoverScreenIsClosedFirst(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 7, pz = Z - 3;
        BlockPos table = new BlockPos(px - 2, Y, pz);
        BlockPos furnace = new BlockPos(px + 2, Y, pz);
        server.runCommand("setblock " + table.getX() + " " + Y + " " + pz + " minecraft:crafting_table");
        server.runCommand("setblock " + furnace.getX() + " " + Y + " " + pz + " minecraft:furnace");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.2 with minecraft:raw_iron 3");
        server.runCommand("item replace entity @p inventory.0 with minecraft:iron_sword");
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> countItem(client, "iron_sword") == 1 && client.player.onGround(), 200);
        leaveOpen(context, body, table);
        body.primitive("selectItem", params("item", "iron_sword"));
        String held = context.computeOnClient(client -> path(client.player.getMainHandItem()));
        check("iron_sword".equals(held), "with a crafting table left open, selectItem left the hand holding " + held);
        leaveOpen(context, body, table);
        JsonObject transfer = new JsonObject();
        JsonArray pos = new JsonArray();
        pos.add(furnace.getX()); pos.add(Y); pos.add(pz);
        transfer.add("pos", pos);
        transfer.addProperty("direction", "bot_to_furnace");
        transfer.addProperty("furnace_slot", "input");
        transfer.addProperty("bot_slot", 2);
        transfer.addProperty("item", "raw_iron");
        transfer.addProperty("count", 3);
        JsonObject terminal = body.command("furnaceTransfer", transfer, 200);
        String menu = context.computeOnClient(client -> client.player.containerMenu.getClass().getSimpleName());
        server.runCommand("setblock " + table.getX() + " " + Y + " " + pz + " minecraft:air");
        server.runCommand("setblock " + furnace.getX() + " " + Y + " " + pz + " minecraft:air");
        check("completed".equals(terminal.get("status").getAsString()),
            "with a crafting table left open, the furnace transfer ended " + terminal.get("status") + " " + terminal.get("reason"));
        check("InventoryMenu".equals(menu), "after the furnace transfer the open menu is " + menu);
    }

    /** A player loads the furnace and goes on: the furnace smelts with its
     * screen closed while the Body walks off and back, and the output is
     * there to take when its time is up. Clicking in the furnace screen is
     * said in the frames as screen_work, so a measure of idle time sees it. */
    private static void smeltInTheBackground(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 7, pz = Z + 3;
        BlockPos furnace = new BlockPos(px + 2, Y, pz);
        server.runCommand("setblock " + furnace.getX() + " " + Y + " " + pz + " minecraft:furnace");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.2 with minecraft:raw_iron 2");
        server.runCommand("item replace entity @p hotbar.3 with minecraft:coal 1");
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> countItem(client, "coal") == 1 && client.player.onGround(), 200);
        String input = body.startCommand("furnaceTransfer", furnaceMove(furnace, "bot_to_furnace", "input", 2, 2), 200);
        JsonObject loaded = body.awaitCommand(input, 200);
        String fuel = body.startCommand("furnaceTransfer", furnaceMove(furnace, "bot_to_furnace", "fuel", 3, 1), 200);
        JsonObject fueled = body.awaitCommand(fuel, 200);
        boolean clicking = java.util.stream.Stream.concat(body.progressFrames(input).stream(), body.progressFrames(fuel).stream())
            .anyMatch(frame -> frame.has("screen_work") && frame.get("screen_work").getAsBoolean());
        String menu = context.computeOnClient(client -> client.player.containerMenu.getClass().getSimpleName());
        int beforeWalk = furnaceOutput(server, furnace);
        JsonObject away = body.awaitCommand(body.startObjective("goto:" + (px - 5) + ":" + Y + ":" + pz, 400), 400);
        JsonObject back = body.awaitCommand(body.startObjective("goto:" + px + ":" + Y + ":" + pz, 400), 400);
        for (int waited = 0; waited < 600 && furnaceOutput(server, furnace) < 2; waited += 20) context.waitTicks(20);
        int smelted = furnaceOutput(server, furnace);
        JsonObject taken = body.command("furnaceTransfer", furnaceMove(furnace, "furnace_to_bot", "output", 4, 2), 200);
        int ingots = countItem(context, "iron_ingot");
        server.runCommand("setblock " + furnace.getX() + " " + Y + " " + pz + " minecraft:air");
        check("completed".equals(loaded.get("status").getAsString()) && "completed".equals(fueled.get("status").getAsString()),
            "loading the furnace ended " + loaded.get("reason") + " / " + fueled.get("reason"));
        check("InventoryMenu".equals(menu), "after loading, the open menu is " + menu);
        check(beforeWalk < 2, "the furnace had finished " + beforeWalk + " before the Body walked off");
        check("completed".equals(away.get("status").getAsString()) && "completed".equals(back.get("status").getAsString()),
            "the walk while the furnace works ended " + away.get("reason") + " / " + back.get("reason"));
        check(smelted == 2, "the furnace finished " + smelted + " of 2 while the Body was away");
        check("completed".equals(taken.get("status").getAsString()) && ingots == 2,
            "taking the output ended " + taken.get("reason") + " with " + ingots + " iron_ingot");
        check(clicking, "no frame said screen_work while the Body clicked in the furnace screen");
    }

    private static JsonObject furnaceMove(BlockPos furnace, String direction, String slot, int botSlot, int count) {
        JsonObject move = new JsonObject();
        JsonArray pos = new JsonArray();
        pos.add(furnace.getX()); pos.add(furnace.getY()); pos.add(furnace.getZ());
        move.add("pos", pos);
        move.addProperty("direction", direction);
        move.addProperty("furnace_slot", slot);
        move.addProperty("bot_slot", botSlot);
        move.addProperty("count", count);
        return move;
    }

    private static int furnaceOutput(TestServerContext server, BlockPos pos) {
        return server.computeOnServer(s -> s.overworld().getBlockEntity(pos)
            instanceof net.minecraft.world.level.block.entity.AbstractFurnaceBlockEntity furnace ? furnace.getItem(2).getCount() : -1);
    }

    private static void leaveOpen(ClientGameTestContext context, BodyIpc body, BlockPos pos) {
        JsonObject look = new JsonObject();
        JsonArray target = new JsonArray();
        target.add(pos.getX() + 0.5); target.add(pos.getY() + 0.5); target.add(pos.getZ() + 0.5);
        look.add("target", target);
        body.primitive("lookAt", look);
        context.waitTicks(5);
        context.runOnClient(client -> client.gameMode.useItemOn(client.player, net.minecraft.world.InteractionHand.MAIN_HAND,
            new net.minecraft.world.phys.BlockHitResult(net.minecraft.world.phys.Vec3.atCenterOf(pos),
                net.minecraft.core.Direction.UP, pos, false)));
        context.waitFor(client -> client.player.containerMenu instanceof net.minecraft.world.inventory.CraftingMenu, 100);
    }

    /** A nearby, unbreakable face can keep the builder busy without a single failed path search. */
    private static void clearStatic(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos feet = new BlockPos(X + 4, Y, Z + 6);
        BlockPos wall = feet.east();
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:diamond_pickaxe");
        server.runCommand("setblock " + wall.getX() + " " + Y + " " + wall.getZ() + " bedrock");
        standAt(context, server, feet);
        context.waitFor(client -> client.level.getBlockState(wall).is(net.minecraft.world.level.block.Blocks.BEDROCK), 100);
        String cell = wall.getX() + ":" + Y + ":" + wall.getZ();
        long start = server.computeOnServer(s -> s.overworld().getGameTime());
        JsonObject result = body.awaitCommand(body.startObjective("clear:" + cell + ":" + cell, 600), 680);
        long ticks = server.computeOnServer(s -> s.overworld().getGameTime()) - start;
        String detail = "ticks=" + ticks + " " + ended(result);
        check(ticks < 520 && "failed".equals(result.get("status").getAsString())
            && "no_net_progress".equals(result.get("reason").getAsString())
            && "bedrock".equals(block(server, wall)) && !body.state().get("builder_active").getAsBoolean(),
            "builder held an unreachable solid until the deadline: " + detail);
        System.out.println("MINEBOT_REGION PASS clearStatic " + detail);
    }

    /** A builder may still own the process while it has paused itself or every route has failed. */
    private static void blockedCuboid(ClientGameTestContext context, TestServerContext server, BodyIpc body, boolean build) {
        int x = X + 6, z = Z + 5;
        server.runCommand("clear @p");
        server.runCommand("gamemode survival @p");
        server.runCommand(fill(x - 2, Y - 1, z - 2, x + 3, Y - 1, z + 2, "stone"));
        server.runCommand(fill(x - 2, Y, z - 2, x + 3, Y + 4, z + 2, "air"));
        standAt(context, server, new BlockPos(x, Y, z));
        String objective;
        if (build) {
            // Half the floor is already there. The inventory contains other blocks but no cobblestone.
            server.runCommand("give @p minecraft:andesite 16");
            server.runCommand("setblock " + (x + 1) + " " + Y + " " + z + " minecraft:cobblestone");
            objective = "build:cobblestone:" + (x + 1) + ":" + Y + ":" + z + ":2:1:1";
        } else {
            // An empty-handed player under a sealed ceiling with the first layer far above.
            server.runCommand(fill(x - 1, Y + 2, z - 1, x + 1, Y + 39, z + 1, "stone"));
            server.runCommand(fill(x - 1, Y + 2, z - 1, x + 1, Y + 2, z + 1, "bedrock"));
            objective = "clear:" + (x - 1) + ":" + (Y + 3) + ":" + (z - 1) + ":" + (x + 1) + ":" + (Y + 39) + ":" + (z + 1);
        }
        try {
            context.waitTicks(5);
            long began = server.computeOnServer(s -> s.overworld().getGameTime());
            JsonObject result = body.awaitCommand(body.startObjective(objective, build ? 240 : 540), 640);
            long took = server.computeOnServer(s -> s.overworld().getGameTime()) - began;
            String reason = build ? "material_exhausted" : "no_net_progress";
            String detail = "ticks=" + took + " " + ended(result);
            check("failed".equals(result.get("status").getAsString()) && reason.equals(result.get("reason").getAsString())
                && took < (build ? 160 : 480), "a stalled cuboid should return before its deadline: " + detail);
            check(!body.state().get("builder_active").getAsBoolean(), "builder retained the Body: " + detail);
            System.out.println("MINEBOT_REGION PASS " + (build ? "buildMissingMaterial" : "clearWithoutRoute") + " " + detail);
        } finally {
            server.runCommand(fill(x - 2, Y, z - 2, x + 3, Y + 39, z + 2, "air"));
            // Let the client apply the column's block updates before the singleplayer world closes.
            context.waitFor(client -> client.level.getBlockState(new BlockPos(x, Y + 39, z)).isAir(), 100);
            context.waitTicks(10);
        }
    }

    /**
     * A clear beside a water pocket and a floor over a lava pool: the clear
     * digs its 3x3x3 box top layer first and the one-block wall keeps the
     * water out; the build lays a 3x3 cobblestone floor over the lava.
     */
    private static void clearAndBuildBesideLiquid(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 22, pz = Z - 10, qx = px + 6;
        BlockPos water = new BlockPos(px + 3, Y + 3, pz), wall = new BlockPos(px + 2, Y + 3, pz);
        server.runCommand(fill(px - 4, Y, pz - 4, px + 10, Y + 4, pz + 4, "stone"));
        server.runCommand(fill(px - 4, Y + 5, pz - 4, px + 10, Y + 8, pz + 4, "air"));
        server.runCommand("setblock " + water.getX() + " " + water.getY() + " " + water.getZ() + " minecraft:water");
        server.runCommand(fill(qx - 1, Y + 4, pz - 1, qx + 1, Y + 4, pz + 1, "lava"));
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        server.runCommand("give @p minecraft:cobblestone 64");
        server.runCommand("effect give @p minecraft:fire_resistance 600 0 true");
        server.runCommand("tp @p " + px + ".5 " + (Y + 5) + " " + (pz - 3) + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getY() == Y + 5, 200);
        try {
            String objective = "clear:" + (px - 1) + ":" + (Y + 2) + ":" + (pz - 1) + ":" + (px + 1) + ":" + (Y + 4) + ":" + (pz + 1);
            String id = body.startObjective(objective, 1800);
            body.control("builder_pause", new JsonObject());
            context.waitTicks(10);
            JsonObject held = body.state();
            check(held.has("builder_held") && held.get("builder_held").getAsBoolean()
                && held.get("builder_paused").getAsBoolean(), "an explicit pause must survive until resume");
            body.control("builder_resume", new JsonObject());
            JsonObject cleared = body.awaitCommand(id, 1900);
            JsonArray edits = body.worldEdits(id);
            int lastY = Integer.MAX_VALUE, breaks = 0;
            boolean topFirst = true;
            for (var raw : edits) {
                JsonObject edit = raw.getAsJsonObject();
                JsonArray at = edit.getAsJsonArray("pos");
                int x = at.get(0).getAsInt(), y = at.get(1).getAsInt(), z = at.get(2).getAsInt();
                boolean inBox = x >= px - 1 && x <= px + 1 && y >= Y + 2 && y <= Y + 4 && z >= pz - 1 && z <= pz + 1;
                if (!inBox || !"break".equals(edit.get("op").getAsString())) continue;
                breaks++;
                if (y > lastY) topFirst = false;
                lastY = Math.min(lastY, y);
            }
            boolean open = context.computeOnClient(client -> {
                for (BlockPos pos : BlockPos.betweenClosed(px - 1, Y + 2, pz - 1, px + 1, Y + 4, pz + 1)) {
                    if (!client.level.getBlockState(pos).isAir()) return false;
                }
                return true;
            });
            boolean waterKept = context.computeOnClient(client -> client.level.getFluidState(water).isSource()
                && !client.level.getBlockState(wall).isAir());
            check("completed".equals(cleared.get("status").getAsString()) && open && waterKept && topFirst && breaks > 0,
                "clear beside water ended " + cleared.get("status") + " " + cleared.get("reason") + " open=" + open
                    + " waterKept=" + waterKept + " topFirst=" + topFirst + " breaks=" + breaks);

            server.runCommand("tp @p " + qx + ".5 " + (Y + 5) + " " + (pz - 3) + ".5");
            context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == qx, 200);
            String build = "build:cobblestone:" + (qx - 1) + ":" + (Y + 4) + ":" + (pz - 1) + ":3:1:3";
            JsonObject built = body.awaitCommand(body.startObjective(build, 1800), 1900);
            boolean floor = context.computeOnClient(client -> {
                for (BlockPos pos : BlockPos.betweenClosed(qx - 1, Y + 4, pz - 1, qx + 1, Y + 4, pz + 1)) {
                    if (!client.level.getBlockState(pos).is(net.minecraft.world.level.block.Blocks.COBBLESTONE)) return false;
                }
                return true;
            });
            check("completed".equals(built.get("status").getAsString()) && floor,
                "floor over lava ended " + built.get("status") + " " + built.get("reason") + " floor=" + floor);
            System.out.println("MINEBOT_REGION PASS clearAndBuildBesideLiquid breaks=" + breaks + " topFirst=" + topFirst
                + " clear=" + cleared.get("reason") + " build=" + built.get("reason"));
        } finally {
            server.runCommand(fill(px - 4, Y, pz - 4, px + 10, Y + 8, pz + 4, "air"));
        }
    }

    /** A search names how deep each water lies under cover; a vertical dig refused for liquid names the cell. */
    private static void liquidCellsAreNamed(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 20, pz = Z + 20;
        BlockPos covered = new BlockPos(px, Y + 1, pz), open = new BlockPos(px + 2, Y + 6, pz);
        server.runCommand(fill(px - 3, Y, pz - 3, px + 3, Y + 6, pz + 3, "stone"));
        server.runCommand("setblock " + covered.getX() + " " + covered.getY() + " " + covered.getZ() + " minecraft:water");
        server.runCommand("setblock " + open.getX() + " " + open.getY() + " " + open.getZ() + " minecraft:water");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        server.runCommand("tp @p " + px + ".5 " + (Y + 7) + " " + (pz - 1) + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getY() == Y + 7, 200);
        try {
            JsonObject query = new JsonObject();
            JsonArray types = new JsonArray();
            types.add("water");
            query.add("block_types", types);
            query.addProperty("radius", 8);
            JsonArray found = body.worldRead("findBlocks", query).getAsJsonObject("data").getAsJsonArray("blocks");
            java.util.Map<BlockPos, JsonObject> byPos = new java.util.HashMap<>();
            for (var raw : found) {
                JsonObject cell = raw.getAsJsonObject();
                byPos.put(new BlockPos(cell.get("x").getAsInt(), cell.get("y").getAsInt(), cell.get("z").getAsInt()), cell);
            }
            JsonObject under = byPos.get(covered), sky = byPos.get(open);
            check(under != null && sky != null, "findBlocks missed a water cell: " + found);
            check(under.get("solid_above").getAsInt() == 5 && sky.get("solid_above").getAsInt() == 0
                && under.get("fluid_source").getAsBoolean() && sky.get("fluid_source").getAsBoolean(),
                "water cover read wrong: covered " + under + " open " + sky);

            JsonObject params = new JsonObject();
            params.addProperty("target_y", Y + 1);
            params.addProperty("max_steps", 8);
            JsonObject terminal = body.command("digDown", params, 600);
            JsonObject liquid = terminal.getAsJsonObject("liquid");
            check("vertical_liquid_hazard".equals(terminal.get("reason").getAsString()) && liquid != null
                && liquid.get("count").getAsInt() == 1, "digDown beside water ended " + terminal);
            JsonObject named = liquid.getAsJsonArray("cells").get(0).getAsJsonObject();
            check((covered.getX() + "," + covered.getY() + "," + covered.getZ()).equals(named.get("pos").getAsString())
                && "water".equals(named.get("fluid_kind").getAsString()) && named.get("fluid_source").getAsBoolean(),
                "the refusal named " + liquid + ", water at " + covered);
            System.out.println("MINEBOT_LIQUID PASS liquidCellsAreNamed covered=" + under.get("solid_above")
                + " open=" + sky.get("solid_above") + " refusal=" + liquid);
        } finally {
            server.runCommand(fill(px - 3, Y, pz - 3, px + 3, Y + 7, pz + 3, "air"));
        }
    }

    /** Under a solid stone column with two
     * air cells for the player, dig_up and go_to_surface ended
     * vertical_no_path at once, without breaking a block. */
    private static void digsUpThroughSolidStone(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X - 4, pz = Z + 10;
        server.runCommand(fill(px - 2, Y, pz - 2, px + 2, Y + 14, pz + 2, "stone"));
        server.runCommand(fill(px, Y, pz, px, Y + 1, pz, "air"));
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        server.runCommand("give @p minecraft:cobblestone 64");
        server.runCommand("tp @p " + px + ".5 " + Y + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getX() == px
            && countItem(client, "cobblestone") == 64, 200);
        JsonObject params = new JsonObject();
        params.addProperty("target_y", Y + 8);
        params.addProperty("max_steps", 16);
        JsonArray scaffold = new JsonArray();
        scaffold.add("cobblestone");
        params.add("scaffold_blocks", scaffold);
        JsonObject terminal = body.command("digUp", params, 1200);
        int y = context.computeOnClient(client -> client.player.blockPosition().getY());
        check("completed".equals(terminal.get("status").getAsString()) && y == Y + 8,
            "digUp under solid stone ended " + terminal.get("status") + " " + terminal.get("reason") + " at y " + y
            + " (wanted " + (Y + 8) + "), path events " + terminal.get("path_events"));
    }

    /** A geometry seen live: standing on its own one-block pillar
     * in a cave three blocks high, stone ceiling above, surface 33 up. */
    private static void digsUpFromAPillarInACave(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        int px = X + 8, pz = Z - 3;
        server.runCommand(fill(px - 3, Y, pz - 3, px + 3, Y + 36, pz + 3, "stone"));
        server.runCommand(fill(px - 2, Y, pz - 2, px + 2, Y + 2, pz + 2, "air"));
        server.runCommand("setblock " + px + " " + Y + " " + pz + " minecraft:cobbled_deepslate");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        server.runCommand("give @p minecraft:cobbled_deepslate 54");
        server.runCommand("tp @p " + px + ".5 " + (Y + 1) + " " + pz + ".5");
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().getY() == Y + 1
            && countItem(client, "cobbled_deepslate") == 54, 200);
        JsonObject params = new JsonObject();
        params.addProperty("target_y", Y + 34);
        params.addProperty("max_steps", 64);
        JsonArray scaffold = new JsonArray();
        scaffold.add("cobbled_deepslate");
        params.add("scaffold_blocks", scaffold);
        JsonObject terminal = body.command("digUp", params, 3000);
        int y = context.computeOnClient(client -> client.player.blockPosition().getY());
        check("completed".equals(terminal.get("status").getAsString()) && y == Y + 34,
            "digUp from a pillar in a cave ended " + terminal.get("status") + " " + terminal.get("reason") + " at y " + y
            + " (wanted " + (Y + 34) + "), path events " + terminal.get("path_events"));
    }

    private static void use(ClientGameTestContext context, BodyIpc body, String item, double x, double y, double z) {
        JsonObject look = new JsonObject();
        JsonArray target = new JsonArray();
        target.add(x); target.add(y); target.add(z);
        look.add("target", target);
        body.primitive("lookAt", look);
        context.waitTicks(2);
        JsonObject use = params("item", item);
        use.addProperty("mode", "once");
        use.addProperty("ticks", 1);
        JsonObject terminal = body.command("useItem", use, 200);
        check("completed".equals(terminal.get("status").getAsString()), "useItem " + item + " ended " + terminal);
        context.waitTicks(10);
    }

    private static void fullHotbar(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with minecraft:diamond_pickaxe");
        String[] filler = {"stone_sword", "torch 16", "dirt 32", "stone_axe", "bread 4", "oak_planks 16", "stone_shovel"};
        for (int slot = 1; slot <= 7; slot++) {
            server.runCommand("item replace entity @p hotbar." + slot + " with minecraft:" + filler[slot - 1]);
        }
        server.runCommand("item replace entity @p hotbar.8 with minecraft:cobblestone 64");
        for (String item : new String[]{"bucket", "water_bucket", "flint_and_steel"}) {
            server.runCommand("give @p minecraft:" + item);
        }
        server.runCommand("tp @p " + (X + 3) + ".5 " + Y + " " + (Z + 4) + ".5");
        // The integrated server may run seconds behind the client's ticks.
        context.waitFor(client -> countItem(client, "flint_and_steel") == 1 && countItem(client, "water_bucket") == 1
            && "diamond_pickaxe".equals(path(client.player.getInventory().getItem(0))), 400);
    }

    /** Up to 100 ticks for server truth to arrive; the checks after it decide. */
    private static void settle(ClientGameTestContext context, java.util.function.BooleanSupplier done) {
        for (int tick = 0; tick < 100 && !done.getAsBoolean(); tick++) context.waitTick();
    }

    private static String serverInventory(TestServerContext server) {
        return server.computeOnServer(s -> {
            var player = s.getPlayerList().getPlayers().get(0);
            StringBuilder out = new StringBuilder();
            for (int slot = 0; slot < 36; slot++) {
                ItemStack stack = player.getInventory().getItem(slot);
                if (!stack.isEmpty()) out.append(slot).append('=').append(path(stack)).append(' ');
            }
            return out + "selected=" + player.getInventory().getSelectedSlot();
        });
    }

    private static String inventory(ClientGameTestContext context) {
        return context.computeOnClient(client -> {
            StringBuilder out = new StringBuilder();
            for (int slot = 0; slot < 36; slot++) {
                ItemStack stack = client.player.getInventory().getItem(slot);
                if (!stack.isEmpty()) out.append(slot).append('=').append(path(stack)).append(' ');
            }
            return out + "selected=" + client.player.getInventory().getSelectedSlot();
        });
    }

    private static int countItem(ClientGameTestContext context, String item) {
        return context.computeOnClient(client -> countItem(client, item));
    }

    private static int countItem(net.minecraft.client.Minecraft client, String item) {
        int total = 0;
        for (int slot = 0; slot < 36; slot++) {
            ItemStack stack = client.player.getInventory().getItem(slot);
            if (!stack.isEmpty() && path(stack).equals(item)) total += stack.getCount();
        }
        return total;
    }

    private static String block(TestServerContext server, BlockPos pos) {
        return server.computeOnServer(s -> BuiltInRegistries.BLOCK.getKey(s.overworld().getBlockState(pos).getBlock()).getPath());
    }

    private static String path(ItemStack stack) {
        return BuiltInRegistries.ITEM.getKey(stack.getItem()).getPath();
    }

    private static String fill(int x1, int y1, int z1, int x2, int y2, int z2, String block) {
        return "fill " + x1 + " " + y1 + " " + z1 + " " + x2 + " " + y2 + " " + z2 + " minecraft:" + block;
    }

    private static JsonObject params(String key, String value) {
        JsonObject object = new JsonObject();
        object.addProperty(key, value);
        return object;
    }

    static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
}
