package dev.minebot.client.body.gametest;

import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.stats.Stats;
import net.minecraft.world.entity.EntitySpawnReason;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.monster.Creeper;

import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

/**
 * The instinct that averts a blow that would kill and lands before the Body
 * could be given another act. Most cases start idle. avertTrioFight runs a
 * fight and avertShieldWalk a route. Each case named with "Off" runs the
 * same scene with the instinct switched off (minebot.avert_blow=off), so the
 * scene is shown to kill or hurt without it.
 *
 * Cases: avertDeadEndSword, avertOpenNoWeapon, avertShieldCorner, avertArrowLow,
 * avertArrowOffset, avertFireballOffset (each also ...Off), avertArrowFull, avertZombieFull, avertCreeperWalkUp, avertTrioFight.
 */
final class AvertGameTests {
    private AvertGameTests() {}

    static void run(ClientGameTestContext context, TestServerContext server, BodyIpc body, String name) {
        boolean off = name.endsWith("Off");
        String scene = off ? name.substring(0, name.length() - 3) : name;
        System.setProperty("minebot.avert_blow", off ? "off" : "on");
        try {
            switch (scene) {
                case "avertDeadEndSword" -> deadEnd(context, server, body, name, off, false);
                case "avertShieldCorner" -> deadEnd(context, server, body, name, off, true);
                case "avertShieldWalk" -> shieldWalk(context, server, body);
                case "avertOpenNoWeapon" -> open(context, server, body, name, off);
                case "avertArrowLow", "avertArrowOffset", "avertFireballOffset", "avertFireballCover" ->
                    projectile(context, server, body, name, off, 2);
                case "avertArrowFull" -> projectile(context, server, body, name, off, 20);
                case "avertBackLedge", "avertBackFlat", "avertBackPillar" -> backLedge(context, server, body, name, off);
                case "avertWhileBurning", "avertBurningPassage" -> whileBurning(context, server, body, name, off);
                case "avertBurningCrater" -> burningCrater(context, server, body, name);
                case "avertBlastLedge", "avertBlastGround", "avertBlastRail", "avertBlastFull",
                    "avertBlastSetback", "avertBlastLip", "avertBlastWater", "avertBlastLava", "avertBlastResistant" ->
                    blastLedge(context, server, body, scene, off);
                case "avertZombieFull" -> zombie(context, server, body, name);
                case "avertCreeperWalkUp" -> walkUp(context, server, body, name);
                case "avertTrioFight" -> trioFight(context, server, body, name);
                case "avertOpenShieldMelee" -> openShieldMelee(context, server, body, name, off);
                default -> throw new AssertionError("no avert case " + name);
            }
        } finally {
            System.clearProperty("minebot.avert_blow");
        }
    }

    /** The world quiet, the Body at full health of this much, nothing in its hands, standing at x, z facing +x. */
    private static void prepare(ClientGameTestContext context, TestServerContext server, int maxHealth, double x, double z) {
        server.runCommand("difficulty normal");
        server.runCommand("time set midnight");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("kill @e[type=!minecraft:player]");
        server.runCommand("fill -6 120 -6 14 126 12 air");
        server.runCommand("clear @p");
        server.runCommand("effect clear @p");
        server.runCommand("attribute @p minecraft:max_health base set " + maxHealth);
        server.runCommand("effect give @p minecraft:instant_health 1 5 true");
        server.runCommand("tp @p " + x + " 120 " + z + " -90 0");
        context.waitFor(c -> c.player.onGround() && c.player.getHealth() >= maxHealth && Math.abs(c.player.getX() - x) < 0.01, 200);
        context.waitTicks(10);
    }

    /** A 1x2 dead end along +x: closed at x=2, open past x=10; the Body at its closed end (3, 120, 4). */
    private static void corridor(TestServerContext server) {
        server.runCommand("fill 2 120 3 10 122 5 stone");
        server.runCommand("fill 3 120 4 10 121 4 air");
    }

    private static int deaths(TestServerContext server) {
        return server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getStats().getValue(Stats.CUSTOM.get(Stats.DEATHS)));
    }

    /** What a watch saw: avert_blow starts, deaths, the least health, the last receipt, and where the creeper was at the first start. */
    private record Seen(int activations, int deaths, float before, float least, float after, String receipt, int firstTick,
                        double creeperAt, boolean creeperSwelling, String creeperSeen) {}

    private static Seen watch(ClientGameTestContext context, TestServerContext server, BodyIpc body, int ticks) {
        int deathsBefore = deaths(server);
        float before = context.computeOnClient(c -> c.player.getHealth());
        float least = before;
        int start = context.computeOnClient(c -> c.player.tickCount);
        java.util.Set<String> ended = new java.util.HashSet<>();
        boolean wasActive = false;
        int starts = 0, firstTick = -1;
        double creeperAt = Double.NaN;
        boolean creeperSwelling = false;
        String receipt = "none";
        StringBuilder creeperSeen = new StringBuilder();
        while (true) {
            int now = context.computeOnClient(c -> c.player.tickCount);
            if (now - start >= ticks) break;
            JsonObject state = body.state();
            JsonObject instinct = state.has("instinct") && state.get("instinct").isJsonObject() ? state.getAsJsonObject("instinct") : null;
            boolean active = instinct != null && instinct.has("active") && !instinct.get("active").isJsonNull()
                && "avert_blow".equals(instinct.get("active").getAsString());
            JsonObject last = instinct != null && instinct.has("last") && instinct.get("last").isJsonObject() ? instinct.getAsJsonObject("last") : null;
            if (last != null && "avert_blow".equals(last.get("kind").getAsString())) {
                JsonObject key = last.deepCopy();
                key.remove("ago_ticks");
                // An episode that started and ended between two samples counts too.
                if (ended.add(key.toString()) && !wasActive) starts++;
                receipt = last.toString();
            }
            if (active && !wasActive) starts++;
            boolean firstNow = (active || last != null && "avert_blow".equals(last.get("kind").getAsString())) && firstTick < 0;
            double[] creeper = context.computeOnClient(c -> {
                for (var e : c.level.getEntities(c.player, c.player.getBoundingBox().inflate(16), e -> e.getType() == EntityType.CREEPER)) {
                    Creeper it = (Creeper) e;
                    return new double[] {c.player.distanceTo(e), it.isIgnited() || it.getSwellDir() > 0 ? 1 : 0};
                }
                return new double[] {Double.NaN, 0};
            });
            if (!Double.isNaN(creeper[0]) && creeperSeen.length() < 600) {
                creeperSeen.append(now - start).append(':').append(Math.round(creeper[0] * 10) / 10.0).append(creeper[1] > 0 ? "s " : " ");
            }
            if (firstNow) {
                firstTick = now - start;
                creeperAt = creeper[0];
                creeperSwelling = creeper[1] > 0;
            }
            wasActive = active;
            float health = context.computeOnClient(c -> c.player.isDeadOrDying() ? 0.0f : c.player.getHealth());
            least = Math.min(least, health);
        }
        float after = context.computeOnClient(c -> c.player.getHealth());
        return new Seen(starts, deaths(server) - deathsBefore, before, least, after, receipt, firstTick, creeperAt, creeperSwelling,
            creeperSeen.toString().trim());
    }

    private static void report(String name, boolean off, Seen seen) {
        System.out.println("MINEBOT_AVERT case=" + name + " instinct=" + (off ? "off" : "on") + " lived=" + (seen.deaths() == 0)
            + " deaths=" + seen.deaths() + " health_before=" + seen.before() + " least_health=" + seen.least()
            + " health_after=" + seen.after() + " health_lost=" + (seen.deaths() > 0 ? "all" : String.valueOf(seen.before() - seen.least()))
            + " activations=" + seen.activations() + " first_tick=" + seen.firstTick()
            + (Double.isNaN(seen.creeperAt()) ? "" : " creeper_at_first=" + Math.round(seen.creeperAt() * 100) / 100.0
                + " creeper_swelling_at_first=" + seen.creeperSwelling())
            + " receipt=" + seen.receipt());
    }

    /** Keep a threat in reach at a dead end through several instinct windows.
     * Returning a stand search to its caller must not lower a live shield. */
    private static void shieldWalk(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        prepare(context, server, 2, 3.5, 4.5);
        corridor(server);
        server.runCommand("item replace entity @p weapon.offhand with shield");
        context.waitTicks(10);
        server.runCommand("summon zombie 4.8 120 4.5 {NoAI:1b,PersistenceRequired:1b}");
        context.waitFor(c -> c.player.isBlocking(), 100);
        String id = body.startObjective("any:near:7:120:4:0|near:8:120:4:0", 600);
        int[] gaps = {0};
        JsonObject result = body.terminal(id, 680, () -> {
            if (!context.computeOnClient(c -> c.player.isBlocking())) gaps[0]++;
        });
        JsonObject nav = result.getAsJsonObject("navigation");
        boolean blocking = context.computeOnClient(c -> c.player.isBlocking());
        System.out.println("MINEBOT_AVERT shieldWalk reason=" + result.get("reason")
            + " blocking=" + blocking + " gaps=" + gaps[0] + " nav=" + nav);
        check("navigation_held_by_instinct".equals(result.get("reason").getAsString())
            && "avert_blow".equals(nav.get("last_instinct").getAsString()) && blocking && gaps[0] == 0
            && nav.get("instinct_since_progress_ms").getAsLong() >= 15000
            && nav.get("no_progress_ms").getAsLong() == nav.get("idle_ms").getAsLong()
                + nav.get("instinct_since_progress_ms").getAsLong(), "walk did not yield under guard " + nav);
        server.runCommand("kill @e[type=zombie]");
        context.waitFor(c -> !c.player.isUsingItem(), 100);
        System.out.println("MINEBOT_AVERT PASS avertShieldWalk");
    }

    /** A creeper lit beside the Body at the closed end of a dead end; a stone sword in hand, or a shield in the off hand. */
    private static void deadEnd(ClientGameTestContext context, TestServerContext server, BodyIpc body, String name, boolean off,
                                boolean shield) {
        prepare(context, server, 20, 3.5, 4.5);
        corridor(server);
        if (shield) server.runCommand("item replace entity @p weapon.offhand with shield");
        else server.runCommand("item replace entity @p weapon.mainhand with stone_sword");
        context.waitTicks(30);
        server.runCommand("summon creeper 4.5 120 4.5 {ignited:1b,PersistenceRequired:1b}");
        Seen seen = watch(context, server, body, 80);
        report(name, off, seen);
        if (off) check(seen.deaths() > 0, name + ": without the instinct the blast did not kill");
        else check(seen.deaths() == 0 && seen.activations() > 0, name + ": the Body did not live by the instinct");
    }

    /** Low-health Body holding an offhand shield on open ground beside a melee attacker:
     * useless leave steps must not beat or drop the shield before it blocks. */
    private static void openShieldMelee(ClientGameTestContext context, TestServerContext server, BodyIpc body, String name, boolean off) {
        prepare(context, server, 2, 3.5, 4.5);
        server.runCommand("item replace entity @p weapon.offhand with shield");
        context.waitTicks(15);
        server.runCommand("summon zombie 5.0 120 4.5 {PersistenceRequired:1b,CanPickUpLoot:0b}");
        Seen seen = watch(context, server, body, 80);
        report(name, off, seen);
        if (off) check(seen.deaths() > 0, name + ": without the instinct the zombie did not kill");
        else check(seen.deaths() == 0 && seen.activations() > 0, name + ": the Body did not survive with offhand shield: " + seen);
    }

    /** A creeper lit two blocks off on open ground; nothing in hand. */
    private static void open(ClientGameTestContext context, TestServerContext server, BodyIpc body, String name, boolean off) {
        prepare(context, server, 20, 3.5, 4.5);
        server.runCommand("summon creeper 5.5 120 4.5 {ignited:1b,PersistenceRequired:1b}");
        Seen seen = watch(context, server, body, 80);
        report(name, off, seen);
        if (off) check(seen.deaths() > 0, name + ": without the instinct the blast did not kill");
        else check(seen.deaths() == 0 && seen.activations() > 0, name + ": the Body did not live by the instinct");
    }

    /** A shot down the corridor. At z=5.08 it misses a box centred at 4.5 but intersects the real player. */
    private static void projectile(ClientGameTestContext context, TestServerContext server, BodyIpc body,
                                   String name, boolean off, int health) {
        boolean covered = name.equals("avertFireballCover");
        boolean offset = covered || name.contains("Offset");
        boolean fireball = name.startsWith("avertFireball");
        prepare(context, server, health, 3.5, offset ? 4.93 : 4.5);
        corridor(server);
        if (offset) server.runCommand("fill 3 120 5 10 121 5 air");
        if (covered) server.runCommand("fill 8 120 4 8 121 5 stone");
        server.runCommand("item replace entity @p weapon.offhand with shield");
        // The client measures fireball damage from its shooter. Keep the owner still and fire just once.
        if (fireball) server.runCommand("summon blaze 13.5 120 5.08 {NoAI:1b,PersistenceRequired:1b}");
        context.waitTicks(20);
        if (fireball) {
            server.runOnServer(s -> {
                var level = s.overworld();
                var owner = level.getEntities(EntityType.BLAZE, e -> true).getFirst();
                var shot = EntityType.SMALL_FIREBALL.create(level, EntitySpawnReason.COMMAND);
                shot.setOwner(owner);
                shot.setPos(12.5, 121.0, 5.08);
                shot.setDeltaMovement(-0.4, 0, 0);
                level.addFreshEntity(shot);
            });
        } else {
            server.runCommand("summon arrow 13.5 121.0 " + (offset ? 5.08 : 4.5)
                + " {Motion:[-1.0d,0.0d,0.0d],NoGravity:1b}");
        }
        Seen seen = watch(context, server, body, 50);
        report(name, off, seen);
        if (covered) {
            check(seen.activations() == 0 && seen.least() == health && seen.deaths() == 0,
                name + ": a shot stopped by stone should take neither health nor control");
        } else if (health > 2) {
            check(seen.activations() == 0, name + ": the instinct took the Body for an arrow that does not kill");
        } else if (off) {
            check(seen.deaths() > 0, name + ": without the instinct the shot did not kill");
        } else {
            check(seen.deaths() == 0 && seen.activations() > 0, name + ": the Body did not live by the instinct");
        }
    }

    /** The fireball took 3.12 of 7 health through iron, then the landing eight blocks below killed. */
    private static void blastLedge(ClientGameTestContext context, TestServerContext server, BodyIpc body,
                                   String name, boolean off) {
        boolean bridge = name.equals("avertBlastLava") || name.equals("avertBlastResistant");
        prepare(context, server, name.equals("avertBlastFull") || bridge ? 20 : 7, 3.5, 4.5);
        server.runCommand("gamerule minecraft:natural_health_regeneration false");
        server.runCommand("gamerule minecraft:mob_griefing false");
        server.runCommand("fill -15 119 -5 17 119 13 stone");
        server.runCommand("fill -15 120 -5 17 127 13 air");
        if (!name.equals("avertBlastGround")) {
            int edge = name.equals("avertBlastSetback") ? 8 : name.equals("avertBlastLip") ? 6 : 5;
            server.runCommand("fill " + edge + " 112 -5 17 119 13 air");
            server.runCommand("fill 5 111 -5 17 111 13 stone");
            if (name.equals("avertBlastWater")) server.runCommand("fill 5 112 -5 17 112 13 water");
        }
        if (name.equals("avertBlastRail")) server.runCommand("fill 4 120 -5 4 125 13 stone");
        if (bridge) {
            // The incoming shot climbs from below a one-cell bridge.
            server.runCommand("fill -8 109 -14 13 119 13 air");
            server.runCommand("fill -8 107 -14 13 108 13 lava");
            server.runCommand("fill -8 119 4 13 119 4 stone");
            if (name.equals("avertBlastResistant")) server.runCommand("effect give @p fire_resistance 30 0 true");
            server.runCommand("tp @p 3.5 120 4.5");
        }
        server.runCommand("item replace entity @p armor.head with iron_helmet");
        server.runCommand("item replace entity @p armor.chest with iron_chestplate");
        server.runCommand("item replace entity @p armor.legs with iron_leggings");
        server.runCommand("item replace entity @p armor.feet with iron_boots");
        server.runCommand("item replace entity @p weapon.offhand with shield");
        server.runCommand("summon ghast -12.5 121 4.5 {NoAI:1b,PersistenceRequired:1b}");
        // Keep the Body busy as in a live action. An idle Body can already dodge this shot.
        server.runCommand("item replace entity @p weapon.mainhand with diamond_pickaxe");
        server.runCommand(bridge ? "setblock 4 119 4 obsidian" : "setblock 3 119 5 obsidian");
        context.waitTicks(15);
        JsonObject mine = new JsonObject();
        mine.add("target", com.google.gson.JsonParser.parseString(bridge ? "[4,119,4]" : "[3,119,5]"));
        mine.addProperty("block_type", "obsidian");
        body.startCommand("mineBlock", mine, 600);
        context.waitFor(c -> c.gameMode instanceof dev.minebot.client.body.mixin.MiningProgressAccessor mining
            && mining.minebot$isDestroying(), 100);
        server.runOnServer(s -> {
            var level = s.overworld();
            var shot = EntityType.FIREBALL.create(level, EntitySpawnReason.COMMAND);
            shot.setOwner(level.getEntities(EntityType.GHAST, e -> true).getFirst());
            if (bridge) {
                shot.setPos(-4.0019, 113.7886, -11.1596);
                shot.setDeltaMovement(0.36, 0.342, 0.753);
            } else {
                shot.setPos(-10.5, 120.85, 4.5);
                shot.setDeltaMovement(0.4, 0.0, 0.0);
            }
            level.addFreshEntity(shot);
        });
        if (name.equals("avertBlastFull")) {
            context.waitFor(c -> !c.level.getEntities(c.player, c.player.getBoundingBox().inflate(20),
                entity -> entity.getType() == EntityType.FIREBALL).isEmpty(), 10);
            JsonObject measured = body.state().getAsJsonArray("projectiles").get(0).getAsJsonObject();
            System.out.println("MINEBOT_AVERT projected " + measured);
            check(measured.getAsJsonArray("projected_landing").get(1).getAsInt() == 112
                && Math.abs(measured.get("impact_damage_after_armour").getAsDouble() - 3.12) < 0.01
                && measured.get("projected_fall_damage").getAsDouble() >= 4,
                name + ": damage and projected landing were not separate " + measured);
        }
        Seen seen = watch(context, server, body, bridge ? 55 : 70);
        report(name, off, seen);
        if (name.equals("avertBlastLava")) {
            check(seen.activations() > 0 && seen.deaths() == 0 && context.computeOnClient(c -> c.player.getY() >= 120),
                name + ": knocked off the bridge");
        } else if (!name.equals("avertBlastLedge") && !name.equals("avertBlastLip")) {
            check(seen.deaths() == 0 && seen.activations() == 0 && (seen.least() < seen.before() || bridge),
                name + ": the same hit with a survivable landing should not take control");
        } else if (off) {
            check(seen.deaths() > 0, name + ": the unaided fall did not kill");
        } else {
            check(seen.deaths() == 0 && seen.activations() > 0, name + ": did not avert the fatal landing");
        }
    }

    /** A second shot is approaching while fire at the Body's feet is already taking health. */
    private static void whileBurning(ClientGameTestContext context, TestServerContext server, BodyIpc body,
                                     String name, boolean off) {
        prepare(context, server, 3, 3.5, 4.5);
        server.runCommand("gamerule minecraft:natural_health_regeneration false");
        server.runCommand("gamerule minecraft:mob_griefing false");
        server.runCommand("fill -32 119 -6 14 119 12 stone");
        server.runCommand("fill -32 120 -6 14 126 12 air");
        server.runCommand("setblock 3 119 4 netherrack");
        server.runCommand("fill 1 120 2 5 120 6 stone keep");
        server.runCommand("setblock 3 120 4 air");
        if (name.startsWith("avertBurningPassage")) {
            // Every dry step is still in the shot's line. Stepping off fire and blocking
            // the shot must be possible in succession.
            server.runCommand("fill -16 120 3 6 124 3 stone");
            server.runCommand("fill -16 120 5 6 124 5 stone");
            server.runCommand("fill 4 120 4 6 124 4 stone");
        }
        server.runCommand("item replace entity @p weapon.offhand with shield");
        server.runCommand("summon ghast -29.5 121 4.5 {NoAI:1b,PersistenceRequired:1b}");
        server.runCommand("tp @p 3.5 120 4.5 90 0");
        context.waitTicks(10);
        server.runOnServer(s -> {
            var level = s.overworld();
            var shot = EntityType.FIREBALL.create(level, EntitySpawnReason.COMMAND);
            shot.setOwner(level.getEntities(EntityType.GHAST, e -> true).getFirst());
            shot.setPos(-26.5, 121.45, 4.5);
            shot.setDeltaMovement(0.3, 0, 0);
            level.setBlockAndUpdate(new net.minecraft.core.BlockPos(3, 120, 4),
                net.minecraft.world.level.block.Blocks.FIRE.defaultBlockState());
            level.addFreshEntity(shot);
        });
        Seen seen = watch(context, server, body, 65);
        report(name, off, seen);
        if (off && name.startsWith("avertBurningPassage")) {
            check(seen.activations() == 0 && seen.least() == 2, name + ": invalid fire control");
            return;
        }
        if (name.equals("avertBurningPassage")) check(seen.activations() > 0 && seen.least() == 2,
            name + ": the first stride did not clear the fire");
        check(seen.deaths() == 0 && seen.least() < 3 && seen.least() > 0
            && context.computeOnClient(c -> c.player.blockPosition().getY() >= 121 ||
                Math.abs(c.player.getX() - 3.5) > 1 || Math.abs(c.player.getZ() - 4.5) > 1),
            name + ": the Body failed to leave the fire while a shot was approaching");
    }

    /** The nine by nine surface around the crater from the save, capped at
     * seven above the support. Translate (-196,+39,+3). Start just before the next fire tick.
     * One incoming projectile, with no earlier step, network lag or other player controls. */
    private static void burningCrater(ClientGameTestContext context, TestServerContext server, BodyIpc body, String name) {
        prepare(context, server, 2, 3.57676, 4.49491);
        server.runCommand("gamerule minecraft:natural_health_regeneration false");
        server.runCommand("gamerule minecraft:mob_griefing false");
        server.runCommand("fill -24 120 -6 14 130 26 air");
        server.runCommand("item replace entity @p armor.head with iron_helmet");
        server.runCommand("item replace entity @p armor.chest with iron_chestplate");
        server.runCommand("item replace entity @p armor.legs with iron_leggings");
        server.runCommand("item replace entity @p armor.feet with iron_boots");
        server.runCommand("item replace entity @p weapon.offhand with shield");
        server.runCommand("item replace entity @p weapon.mainhand with iron_sword");
        server.runCommand("summon ghast -23 126 26 {NoAI:1b,PersistenceRequired:1b}");
        server.runOnServer(s -> {
            var level = s.overworld();
            String[] tops = {"777753210", "774322100", "632211110", "420011100", "210000000",
                "111110000", "111000000", "100000000", "100000000"};
            for (int z = 0; z < tops.length; z++) {
                for (int x = 0; x < tops[z].length(); x++) {
                    for (int h = 0; h <= tops[z].charAt(x) - '0'; h++) {
                        level.setBlockAndUpdate(new net.minecraft.core.BlockPos(x - 1, 119 + h, z),
                            net.minecraft.world.level.block.Blocks.NETHERRACK.defaultBlockState());
                    }
                }
            }
            s.getPlayerList().getPlayers().getFirst().setHealth(1.18005f);
        });
        context.waitTicks(12);
        server.runOnServer(s -> {
            var level = s.overworld();
            var shot = EntityType.FIREBALL.create(level, EntitySpawnReason.COMMAND);
            shot.setOwner(level.getEntities(EntityType.GHAST, e -> true).getFirst());
            shot.setPos(-19.94826, 125.56103, 23.91033);
            shot.setDeltaMovement(0.33, -0.05115, -0.269);
            for (int[] cell : new int[][]{{1,120,3}, {2,120,4}, {3,120,4}, {2,121,5}})
                level.setBlockAndUpdate(new net.minecraft.core.BlockPos(cell[0], cell[1], cell[2]),
                    net.minecraft.world.level.block.Blocks.FIRE.defaultBlockState());
            level.addFreshEntity(shot);
        });
        Seen seen = watch(context, server, body, 60);
        report(name, false, seen);
        check(seen.deaths() == 0 && seen.least() < 1 && seen.least() > 0,
            name + ": failed to escape after the first contact burn");
    }

    /** An attacker is close enough for the last-resort back step. The only drop is behind us.
     * Holding it still isolates a fall caused by the Body's own keys from a second hit. */
    private static void backLedge(ClientGameTestContext context, TestServerContext server, BodyIpc body,
                                 String name, boolean off) {
        prepare(context, server, 2, 3.5, 4.5);
        if (!name.equals("avertBackFlat")) {
            server.runCommand("fill 4 110 -6 14 119 12 air");
            server.runCommand("fill 4 109 -6 14 109 12 stone");
            if (name.equals("avertBackPillar")) {
                server.runCommand("fill 2 110 -6 3 119 3 air");
                server.runCommand("fill 2 110 5 3 119 12 air");
                server.runCommand("fill 2 109 -6 3 109 12 stone");
            }
        }
        context.waitTicks(12);
        server.runCommand("summon zombie 2.3 120 4.5 {NoAI:1b,PersistenceRequired:1b}");
        server.runCommand("attribute @e[type=zombie,limit=1] knockback_resistance base set 1");
        Seen seen = watch(context, server, body, 60);
        report(name, off, seen);
        check(seen.deaths() == 0 && seen.least() == seen.before() && (off ? seen.activations() == 0 : seen.activations() > 0)
            && context.computeOnClient(c -> c.player.getY() >= 120.0 && c.player.onGround()),
            name + ": backed off a ledge");
        if (name.equals("avertBackFlat")) check(context.computeOnClient(c -> c.player.getX() > 4.5),
            name + ": did not back away on a clear floor");
    }

    /** A zombie hitting a Body at full health for ten seconds (regeneration keeps it full): never a blow that kills. */
    private static void zombie(ClientGameTestContext context, TestServerContext server, BodyIpc body, String name) {
        prepare(context, server, 20, 3.5, 4.5);
        server.runCommand("effect give @p minecraft:regeneration 30 4 true");
        server.runCommand("summon zombie 5.5 120 4.5 {PersistenceRequired:1b,CanPickUpLoot:0b}");
        Seen seen = watch(context, server, body, 200);
        report(name, false, seen);
        check(seen.least() < 20.0f, name + ": the zombie never struck: " + seen);
        check(seen.activations() == 0, name + ": the instinct took the Body for blows that do not kill");
    }

    /** A creeper walking up from six blocks: the instinct waits until its blast lands within the latency. */
    private static void walkUp(ClientGameTestContext context, TestServerContext server, BodyIpc body, String name) {
        prepare(context, server, 20, 3.5, 4.5);
        server.runCommand("summon creeper 9.5 120 4.5 {PersistenceRequired:1b}");
        Seen seen = watch(context, server, body, 200);
        report(name, false, seen);
        System.out.println("MINEBOT_AVERT case=" + name + " creeper_track=" + seen.creeperSeen());
        // Its blast lands within the latency only once it stands where it swells (3 blocks, a cell's
        // half diagonal more as the cells are walked) or swells already.
        check(seen.firstTick() >= 0, name + ": the instinct never started");
        check(seen.creeperSwelling() || seen.creeperAt() <= 3.0 + Math.sqrt(0.5), name + ": it started with the creeper at "
            + seen.creeperAt());
    }

    /**
     * Three creepers walking up to a Body at full health that fights them with
     * the engage run, as the fight controller's own trio case does. Their
     * blasts together would kill, but the run is the chosen answer and its
     * motor holds the same acts: while it runs, the instinct never takes the
     * Body; the instinct facts say held_by_run instead, and must say it at
     * least once, or no killing blow came and the case shows nothing.
     */
    private static void trioFight(ClientGameTestContext context, TestServerContext server, BodyIpc body, String name) {
        prepare(context, server, 20, 3.5, 4.5);
        server.runCommand("fill -6 119 -6 14 119 12 stone");
        server.runCommand("gamerule minecraft:mob_griefing false");
        server.runCommand("item replace entity @p hotbar.1 with minecraft:iron_sword");
        server.runCommand("item replace entity @p weapon.offhand with minecraft:shield");
        for (String piece : new String[] {"armor.head iron_helmet", "armor.chest iron_chestplate", "armor.legs iron_leggings", "armor.feet iron_boots"}) {
            String[] p = piece.split(" ");
            server.runCommand("item replace entity @p " + p[0] + " with minecraft:" + p[1]);
        }
        int[][] from = {{10, 0}, {-9, 6}, {2, -10}};
        for (int[] f : from) server.runCommand("summon minecraft:creeper " + (3.5 + f[0]) + " 120 " + (4.5 + f[1]) + " {PersistenceRequired:1b}");
        context.waitFor(c -> c.level.getEntities(c.player, c.player.getBoundingBox().inflate(16), e -> e.getType() == EntityType.CREEPER).size() >= 3, 200);
        int deathsBefore = deaths(server);
        java.util.Set<String> receipts = new java.util.HashSet<>();
        int[] duringRun = {0}, held = {0}, samples = {0};
        String[] lastSeen = {"none"};
        java.util.function.Consumer<Boolean> look = inRun -> {
            JsonObject state = body.state();
            JsonObject instinct = state.has("instinct") && state.get("instinct").isJsonObject() ? state.getAsJsonObject("instinct") : null;
            if (instinct == null) return;
            if (inRun) samples[0]++;
            boolean active = instinct.has("active") && !instinct.get("active").isJsonNull() && "avert_blow".equals(instinct.get("active").getAsString());
            if (inRun && active) duringRun[0]++;
            if (inRun && instinct.has("held_by_run") && "avert_blow".equals(instinct.get("held_by_run").getAsString())) held[0]++;
            JsonObject last = instinct.has("last") && instinct.get("last").isJsonObject() ? instinct.getAsJsonObject("last") : null;
            if (last != null && "avert_blow".equals(last.get("kind").getAsString())) {
                JsonObject key = last.deepCopy();
                key.remove("ago_ticks");
                if (receipts.add(key.toString())) {
                    lastSeen[0] = last.toString();
                    if (inRun) duringRun[0]++;
                }
            }
        };
        look.accept(false);
        int runs = 0;
        long begun = context.computeOnClient(c -> c.level.getGameTime());
        java.util.function.IntSupplier alive = () -> server.computeOnServer(s -> {
            int n = 0;
            for (var e : s.overworld().getAllEntities()) if (e.getType() == EntityType.CREEPER && e.isAlive()) n++;
            return n;
        });
        while (context.computeOnClient(c -> c.level.getGameTime()) - begun < 1500) {
            String id = server.computeOnServer(s -> {
                var p = s.getPlayerList().getPlayers().getFirst();
                net.minecraft.world.entity.Entity best = null;
                for (var e : s.overworld().getAllEntities())
                    if (e.getType() == EntityType.CREEPER && e.isAlive() && (best == null || e.distanceTo(p) < best.distanceTo(p))) best = e;
                return best == null ? "" : best.getUUID().toString();
            });
            if (id.isEmpty()) break;
            JsonObject fight = new JsonObject();
            fight.addProperty("target_id", id);
            fight.addProperty("style", "fight");
            fight.addProperty("disengage_health", 0);
            String work = body.startCommand("engageEntity", fight, 900);
            body.terminal(work, 900, () -> look.accept(true));
            runs++;
            look.accept(false);
        }
        int died = deaths(server) - deathsBefore;
        System.out.println("MINEBOT_AVERT case=" + name + " runs=" + runs + " lived=" + (died == 0) + " activations_during_run=" + duringRun[0]
            + " held_by_run_samples=" + held[0] + " creepers_left=" + alive.getAsInt() + " samples=" + samples[0] + " receipts=" + receipts.size() + " last=" + lastSeen[0]);
        check(runs > 0 && samples[0] > 0, name + ": no fight run was watched");
        // Without a blow that would kill during the run the case shows nothing.
        check(held[0] > 0, name + ": no killing blow came during the fight run, so nothing was held off");
        check(duringRun[0] == 0, name + ": the instinct took the Body during the fight run");
    }
}
