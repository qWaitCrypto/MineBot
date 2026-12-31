package dev.minebot.client.body.gametest;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import net.fabricmc.fabric.api.client.gametest.v1.FabricClientGameTest;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestSingleplayerContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.core.registries.Registries;
import net.minecraft.tags.StructureTags;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.AABB;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Locale;

/**
 * Stage three of the way to the End, on the real client: eyes thrown and read
 * (enderEye), two throws far apart crossed by the production use_item tool and
 * each eye's end said as the server saw it (eyeTriangulate), and a frame ring
 * read, filled and walked into (endPortalFrames).
 */
public class EnderEyeClientGameTest implements FabricClientGameTest {
    /** Seeds with a stronghold near spawn; each gets the throw setups below. */
    private static final String[] SEEDS = {"824729318740019200", "-4172144997902289642"};
    /** {distance from the stronghold, bearing from it in degrees, turn of the walk from that bearing in degrees}. */
    private static final int[][] SETUPS = {{140, 20, 90}, {420, 200, 70}, {800, 110, 90}, {600, 300, 15}};
    private static final int WALK = 60;
    private static final int SKY = 200;

    @Override
    public void runTest(ClientGameTestContext context) {
        String only = System.getenv().getOrDefault("MINEBOT_GAMETEST_CASE", "");
        if (only.equals("enderEye")) enderEye(context);
        if (only.equals("eyeTriangulate")) eyeTriangulate(context);
        if (only.equals("endPortalFrames")) endPortalFrames(context);
    }

    private static TestSingleplayerContext seeded(ClientGameTestContext context, String seed) {
        return context.worldBuilder().setUseConsistentSettings(false).adjustSettings(settings -> {
            settings.setName("MineBotEnderEyeTest");
            settings.setSeed(seed);
            settings.setGenerateStructures(true);
        }).create();
    }

    private static BlockPos eyeTarget(TestServerContext server, BlockPos from) {
        return server.computeOnServer(s -> {
            var nearest = s.overworld().getChunkSource().getGenerator().findNearestMapStructure(
                s.overworld(), s.registryAccess().lookupOrThrow(Registries.STRUCTURE)
                    .getOrThrow(StructureTags.EYE_OF_ENDER_LOCATED), from, 100, false);
            return nearest == null ? null : nearest.getFirst();
        });
    }

    private static void enderEye(ClientGameTestContext context) {
        try (TestSingleplayerContext world = seeded(context, SEEDS[0])) {
            TestServerContext server = world.getServer();
            server.runCommand("difficulty peaceful");
            server.runCommand("gamemode survival @p");
            world.getClientLevel().waitForChunksDownload();
            BlockPos stronghold = eyeTarget(server, BlockPos.ZERO);
            check(stronghold != null, "seeded normal world has no eye-located stronghold");
            server.runCommand("forceload add " + (stronghold.getX() - 16) + " " + (stronghold.getZ() - 16)
                + " " + (stronghold.getX() + 16) + " " + (stronghold.getZ() + 16));
            server.runCommand("give @p minecraft:ender_eye 1");
            server.runCommand("give @p minecraft:snowball 1");
            // Both throws from a stand in open sky: at Y=100 this column is inside the mountain.
            BlockPos stand = new BlockPos(stronghold.getX() + 40, 179, stronghold.getZ() + 40);
            server.runCommand("forceload add " + stand.getX() + " " + stand.getZ());
            for (int tick = 0; !server.computeOnServer(s -> s.overworld().isLoaded(stand)); tick++) {
                check(tick < 400, "the stand's chunk did not load");
                context.waitTick();
            }
            server.runCommand("setblock " + stand.getX() + " " + stand.getY() + " " + stand.getZ() + " minecraft:barrier");
            server.runCommand("tp @p " + (stand.getX() + 0.5) + " " + (stand.getY() + 1) + " " + (stand.getZ() + 0.5));
            context.waitFor(client -> client.player != null && client.player.onGround() && client.player.getInventory().countItem(
                net.minecraft.world.item.Items.ENDER_EYE) == 1, 200);
            context.waitTicks(30);
            try (BodyIpc body = BodyIpc.connect(context)) {
                // Shut in obsidian, the Body digs out by instinct: a throw asked meanwhile
                // still ends at its deadline, says the instinct held the Body, and keeps the eye.
                String cells = (stand.getX() - 1) + " " + (stand.getY() + 1) + " " + (stand.getZ() - 1) + " "
                    + (stand.getX() + 1) + " " + (stand.getY() + 2) + " " + (stand.getZ() + 1);
                server.runCommand("fill " + cells + " minecraft:obsidian");
                context.waitTicks(10);
                JsonObject buried = new JsonObject();
                buried.addProperty("item", "ender_eye");
                JsonObject held = body.command("useItem", buried, 40);
                check("timeout".equals(held.get("status").getAsString()) && "dig_out".equals(
                    held.getAsJsonObject("instinct").get("active").getAsString()), "a throw held by digging out: " + held);
                server.runCommand("fill " + cells + " minecraft:air");
                context.waitFor(client -> client.player.onGround() && client.player.getInventory().countItem(
                    net.minecraft.world.item.Items.ENDER_EYE) == 1, 100);
                context.waitTicks(20);
                JsonObject use = new JsonObject();
                use.addProperty("item", "ender_eye");
                JsonObject terminal = body.command("useItem", use, 100);
                check("completed".equals(terminal.get("status").getAsString()),
                    "eye use failed: " + terminal);
                JsonArray eyeDirection = observedDirection(context, body, "eye_of_ender");
                double[] eyeTarget = {stronghold.getX() - (stronghold.getX() + 40),
                    stronghold.getZ() - (stronghold.getZ() + 40)};
                assertDirection(eyeDirection, eyeTarget);

                // Throw a little upward: a snowball thrown at the feet lands before the first state sample.
                JsonObject look = new JsonObject();
                JsonArray ahead = context.computeOnClient(client -> {
                    JsonArray point = new JsonArray();
                    point.add(client.player.getX() + 10); point.add(client.player.getEyeY() + 6); point.add(client.player.getZ());
                    return point;
                });
                look.add("target", ahead);
                body.primitive("lookAt", look);
                JsonObject snowballUse = new JsonObject();
                snowballUse.addProperty("item", "snowball");
                JsonObject snowballTerminal = body.command("useItem", snowballUse, 100);
                check("completed".equals(snowballTerminal.get("status").getAsString()),
                    "snowball use failed: " + snowballTerminal);
                JsonArray snowballDirection = observedDirection(context, body, "snowball");
                check(snowballDirection.get(0).getAsDouble() != 0
                    || snowballDirection.get(1).getAsDouble() != 0, "snowball horizontal path was not observed");
            }
        }
    }

    /**
     * Two eyes thrown WALK blocks apart, the Body walking between them on a
     * bridge in the sky, through the production tools: the second throw's
     * crossing is measured against the place the server sends eyes to. Each
     * eye's end as the tool said it (dropped or gone) is checked against the
     * eye items the server holds, and a dropped eye is picked up.
     */
    private static void eyeTriangulate(ClientGameTestContext context) {
        List<String> failures = new ArrayList<>();
        List<Double> errors = new ArrayList<>();
        for (String seed : SEEDS) {
            try (TestSingleplayerContext world = seeded(context, seed)) {
                TestServerContext server = world.getServer();
                server.runCommand("difficulty peaceful");
                server.runCommand("gamemode survival @p");
                server.runCommand("gamerule doDaylightCycle false");
                server.runCommand("gamerule commandBlockOutput false");
                server.runCommand("time set day");
                world.getClientLevel().waitForChunksDownload();
                BlockPos stronghold = eyeTarget(server, BlockPos.ZERO);
                check(stronghold != null, "seed " + seed + " has no eye-located stronghold");
                for (int[] setup : SETUPS) {
                    String label = "seed=" + seed + " R=" + setup[0] + " bearing=" + setup[1] + " turn=" + setup[2];
                    double bearing = Math.toRadians(setup[1]);
                    double walk = bearing + Math.toRadians(setup[2]);
                    int ax = stronghold.getX() + (int) Math.round(setup[0] * Math.cos(bearing));
                    int az = stronghold.getZ() + (int) Math.round(setup[0] * Math.sin(bearing));
                    try {
                        errors.add(triangulateOnce(context, server, ax, az, walk, label, true));
                        System.out.println("EYE_TRIANGULATE PASS " + label);
                    } catch (AssertionError failure) {
                        failures.add(label + ": " + failure.getMessage());
                        System.out.println("EYE_TRIANGULATE FAIL " + label + " " + failure.getMessage());
                    }
                }
                // Two throws either side of the line where the nearest stronghold changes.
                BlockPos other = eyeTarget(server, new BlockPos(-stronghold.getX() * 2, SKY, -stronghold.getZ() * 2));
                if (other != null && !other.equals(stronghold)) {
                    double ux = other.getX() - stronghold.getX(), uz = other.getZ() - stronghold.getZ();
                    double length = Math.hypot(ux, uz);
                    ux /= length; uz /= length;
                    double low = 0, high = length;
                    while (high - low > 1) {
                        double mid = (low + high) / 2;
                        BlockPos at = new BlockPos((int) Math.round(stronghold.getX() + ux * mid), SKY,
                            (int) Math.round(stronghold.getZ() + uz * mid));
                        if (stronghold.equals(eyeTarget(server, at))) low = mid; else high = mid;
                    }
                    double edge = (low + high) / 2;
                    // From the near side, a walk across the line at an angle: the second throw goes to the other one.
                    int ax = (int) Math.round(stronghold.getX() + ux * (edge - 25) + uz * 20);
                    int az = (int) Math.round(stronghold.getZ() + uz * (edge - 25) - ux * 20);
                    double walk = Math.atan2(uz * WALK - (-ux * 40), ux * WALK - uz * 40);
                    String label = "seed=" + seed + " straddle " + stronghold.getX() + "," + stronghold.getZ() + "|"
                        + other.getX() + "," + other.getZ();
                    try {
                        triangulateOnce(context, server, ax, az, walk, label, false);
                        System.out.println("EYE_TRIANGULATE PASS " + label);
                    } catch (AssertionError failure) {
                        failures.add(label + ": " + failure.getMessage());
                        System.out.println("EYE_TRIANGULATE FAIL " + label + " " + failure.getMessage());
                    }
                } else {
                    failures.add("seed=" + seed + " straddle: no second stronghold found from the far side");
                }
            }
        }
        List<Double> sorted = new ArrayList<>(errors);
        Collections.sort(sorted);
        System.out.println("EYE_TRIANGULATE ERRORS " + sorted);
        check(failures.isEmpty(), "triangulation setups failed: " + failures);
    }

    /**
     * sameTarget: both throws go to one stronghold and the crossing is measured
     * against it; otherwise the two eyes fly to different strongholds and no
     * crossing may be said. A command block under the landing spawns a
     * short-lived item every tick, so new entities appear as each eye does.
     */
    private static double triangulateOnce(ClientGameTestContext context, TestServerContext server, int ax, int az,
                                          double walk, String label, boolean sameTarget) {
        int bx = ax + (int) Math.round(WALK * Math.cos(walk));
        int bz = az + (int) Math.round(WALK * Math.sin(walk));
        int margin = 20;
        String box = Math.min(ax, bx) - margin + " " + (Math.min(az, bz) - margin) + " "
            + (Math.max(ax, bx) + margin) + " " + (Math.max(az, bz) + margin);
        server.runCommand("forceload add " + box);
        context.waitTicks(40);
        // Two landings in the sky, wide enough that a dropped eye lands on them, and the bridge between.
        for (int[] at : new int[][]{{ax, az}, {bx, bz}}) {
            server.runCommand(fill(at[0] - margin, SKY - 1, at[1] - margin, at[0] + margin, SKY - 1, at[1] + margin, "stone"));
            server.runCommand(fill(at[0] - margin, SKY, at[1] - margin, at[0] + margin, SKY + 4, at[1] + margin, "air"));
        }
        for (int step = 0; step <= WALK; step++) {
            int x = ax + (int) Math.round(step * Math.cos(walk)), z = az + (int) Math.round(step * Math.sin(walk));
            server.runCommand(fill(x - 1, SKY - 1, z - 1, x + 1, SKY - 1, z + 1, "stone"));
            server.runCommand(fill(x - 1, SKY, z - 1, x + 1, SKY + 3, z + 1, "air"));
        }
        // Spawners for the stray entities, one under each landing.
        for (int[] at : new int[][]{{ax, az}, {bx, bz}}) {
            server.runCommand("setblock " + (at[0] + 3) + " " + (SKY - 6) + " " + (at[1] + 3)
                + " minecraft:repeating_command_block{auto:1b,Command:\"summon item ~ ~1 ~ {Item:{id:\\\"minecraft:cobblestone\\\",count:1},Age:5980,PickupDelay:32767}\"}");
        }
        try {
            return throwTwice(context, server, ax, az, bx, bz, label, sameTarget);
        } finally {
            removeSpawners(server, ax, az, bx, bz);
            server.runCommand("forceload remove " + box);
        }
    }

    private static double throwTwice(ClientGameTestContext context, TestServerContext server, int ax, int az, int bx, int bz,
                                     String label, boolean sameTarget) {
        server.runCommand("kill @e[type=item]");
        server.runCommand("clear @p");
        server.runCommand("give @p minecraft:ender_eye 2");
        server.runCommand("tp @p " + (ax + 0.5) + " " + SKY + " " + (az + 0.5));
        BlockPos start = new BlockPos(ax, SKY, az);
        for (int tick = 0; !context.computeOnClient(client -> client.player.onGround() && client.player.blockPosition().equals(start)
            && client.player.getInventory().countItem(net.minecraft.world.item.Items.ENDER_EYE) == 2); tick++) {
            check(tick < 1200, "the Body did not stand on landing A: " + context.computeOnClient(client ->
                client.player.position() + " ground=" + client.player.onGround() + " eyes="
                    + client.player.getInventory().countItem(net.minecraft.world.item.Items.ENDER_EYE)
                    + " chunk=" + client.level.hasChunk(ax >> 4, az >> 4)));
            context.waitTick();
        }
        context.waitTicks(10);
        BlockPos targetA = eyeTarget(server, start);
        BlockPos targetB = eyeTarget(server, new BlockPos(bx, SKY, bz));
        check(targetA != null && targetB != null && targetA.equals(targetB) == sameTarget,
            "eye targets from A and B: " + targetA + " " + targetB + " (one place expected: " + sameTarget + ")");

        JsonArray plan = new JsonArray();
        plan.add(step("throw A", "use_item", object("item", "ender_eye")));
        JsonObject walkTo = new JsonObject();
        walkTo.add("pos", cells(bx, SKY, bz));
        walkTo.addProperty("radius", 1);
        walkTo.addProperty("timeout_s", 120);
        plan.add(step("walk to B", "move_to", walkTo));
        plan.add(step("throw B", "use_item", object("item", "ender_eye")));
        List<String> lines = Collections.synchronizedList(new ArrayList<>());
        ConfinedWorkClientGameTest.runProcess(context, "--plan", plan.toString(), 20 * 180, lines);
        // An eye flies about four seconds; any still flying when the tool stopped has ended by now.
        context.waitTicks(120);
        List<JsonObject> results = new ArrayList<>();
        for (String line : lines) results.add(JsonParser.parseString(line).getAsJsonObject().getAsJsonObject("result"));
        check(results.size() == 3, "plan stopped early: " + lines);
        for (JsonObject result : results) check(result.get("success").getAsBoolean(), "step failed: " + brief(result));

        JsonObject throwA = results.get(0).getAsJsonObject("metrics").getAsJsonObject("thrown_entity");
        JsonObject throwB = results.get(2).getAsJsonObject("metrics").getAsJsonObject("thrown_entity");
        check(throwA != null && throwB != null, "a throw was not followed: " + brief(results.get(0)) + " / " + brief(results.get(2)));
        check("eye_of_ender".equals(throwA.get("entity_type").getAsString())
            && "eye_of_ender".equals(throwB.get("entity_type").getAsString()),
            "a throw followed another entity: " + throwA.get("entity_type") + " / " + throwB.get("entity_type"));
        double angleA = angle(throwA, targetA), angleB = angle(throwB, targetB);
        JsonObject crossing = results.get(2).getAsJsonObject("metrics").getAsJsonObject("thrown_entity_crossing");
        check(crossing != null, "the second throw reported no crossing: " + brief(results.get(2)));
        if (!sameTarget) {
            System.out.println(String.format(Locale.ROOT, "EYE_TRIANGULATE %s targets=%s|%s dirErrA=%.3fdeg dirErrB=%.3fdeg crossing=%s",
                label, targetA.toShortString(), targetB.toShortString(), angleA, angleB, crossing));
            check(!"intersection".equals(crossing.get("status").getAsString()),
                "throws toward two strongholds were said to cross: " + crossing);
            return -1;
        }
        check("intersection".equals(crossing.get("status").getAsString()), "no crossing: " + crossing);
        JsonArray at = crossing.getAsJsonArray("position");
        double error = Math.hypot(at.get(0).getAsDouble() - targetA.getX(), at.get(1).getAsDouble() - targetA.getZ());
        double rayAngle = Math.toDegrees(Math.acos(Math.max(-1, Math.min(1,
            dot(throwA.getAsJsonArray("direction"), throwB.getAsJsonArray("direction"))))));

        String endA = throwA.get("ended").getAsString(), endB = throwB.get("ended").getAsString();
        int itemsA = eyeItems(server, ax, az), itemsB = eyeItems(server, bx, bz);
        System.out.println(String.format(Locale.ROOT,
            "EYE_TRIANGULATE %s target=%d,%d crossing=%.1f,%.1f error=%.2f rays=%.2fdeg dirErrA=%.3fdeg dirErrB=%.3fdeg "
                + "ticksA=%s ticksB=%s endA=%s itemsA=%d endB=%s itemsB=%d fact=%s",
            label, targetA.getX(), targetA.getZ(), at.get(0).getAsDouble(), at.get(1).getAsDouble(), error, rayAngle,
            angleA, angleB, throwA.get("ticks_observed"), throwB.get("ticks_observed"), endA, itemsA, endB, itemsB,
            crossing.get("fact")));
        check(endA.equals(itemsA > 0 ? "dropped" : "gone"), "throw A said " + endA + " but the server holds " + itemsA + " eye items there");
        check(endB.equals(itemsB > 0 ? "dropped" : "gone"), "throw B said " + endB + " but the server holds " + itemsB + " eye items there");
        if (itemsB > 0) {
            // The stray items stop and are gone in a second: the pickup is of the eye alone.
            removeSpawners(server, ax, az, bx, bz);
            context.waitTicks(40);
            JsonObject pickup = new JsonObject();
            pickup.add("expected_items", strings("ender_eye"));
            pickup.addProperty("radius", 16);
            JsonObject picked = ConfinedWorkClientGameTest.runProcess(context, "pickup_items", pickup.toString(), 20 * 60, null);
            context.waitTicks(10);
            int held = context.computeOnClient(client -> client.player.getInventory().countItem(net.minecraft.world.item.Items.ENDER_EYE));
            check(held == 1, "the dropped eye was not picked up: held " + held + " " + brief(picked));
        }
        return error;
    }

    /**
     * A ring of twelve frames with four eyes missing, one on each side: the
     * Body reads which frames lack an eye (read_area), fills those
     * (use_on_block), and walks into the portal they open (move_to).
     */
    private static void endPortalFrames(ClientGameTestContext context) {
        try (TestSingleplayerContext world = context.worldBuilder().create()) {
            TestServerContext server = world.getServer();
            server.runCommand("difficulty peaceful");
            server.runCommand("time set day");
            server.runCommand("gamemode survival @p");
            server.runCommand("forceload add -32 -32 32 32");
            world.getClientLevel().waitForChunksDownload();
            int y = 100;
            server.runCommand(fill(-12, y - 3, -12, 12, y - 1, 12, "stone"));
            server.runCommand(fill(-12, y, -12, 12, y + 8, 12, "air"));
            // The portal's inside is x 0..2, z 0..2; each frame faces it.
            List<int[]> missing = List.of(new int[]{1, -1}, new int[]{0, 3}, new int[]{-1, 2}, new int[]{3, 1});
            for (int i = 0; i < 3; i++) {
                frame(server, i, y, -1, "south", missing);
                frame(server, i, y, 3, "north", missing);
                frame(server, -1, y, i, "east", missing);
                frame(server, 3, y, i, "west", missing);
            }
            server.runCommand("kill @e[type=item]");
            server.runCommand("give @p minecraft:ender_eye 6");
            server.runCommand("tp @p 1.5 " + y + " 7.5");
            context.waitFor(client -> client.player.onGround()
                && client.player.getInventory().countItem(net.minecraft.world.item.Items.ENDER_EYE) == 6, 400);
            context.waitTicks(10);

            JsonObject area = new JsonObject();
            area.add("start", cells(-1, y, -1));
            area.add("end", cells(3, y, 3));
            area.addProperty("expect", "end_portal_frame");
            JsonObject read = ConfinedWorkClientGameTest.runProcess(context, "read_area", area.toString(), 20 * 30, null);
            check(read.get("success").getAsBoolean(), "read_area failed: " + brief(read));
            List<int[]> empty = new ArrayList<>();
            for (var value : read.getAsJsonObject("metrics").getAsJsonArray("blocks")) {
                JsonObject block = value.getAsJsonObject();
                if (!"minecraft:end_portal_frame".equals(block.get("type").getAsString())) continue;
                if ("false".equals(block.getAsJsonObject("properties").get("eye").getAsString())) {
                    empty.add(new int[]{block.get("x").getAsInt(), block.get("z").getAsInt()});
                }
            }
            check(empty.size() == 4 && missing.stream().allMatch(m -> empty.stream().anyMatch(e -> e[0] == m[0] && e[1] == m[1])),
                "read_area did not say which frames lack an eye: " + empty.stream().map(e -> e[0] + "," + e[1]).toList());
            System.out.println("END_FRAMES read " + empty.size() + " frames without an eye");

            JsonArray plan = new JsonArray();
            for (int[] frame : empty) {
                JsonObject params = new JsonObject();
                params.add("pos", cells(frame[0], y, frame[1]));
                params.addProperty("item", "ender_eye");
                JsonObject expected = new JsonObject();
                expected.addProperty("eye", "true");
                params.add("expected_properties", expected);
                plan.add(step("fill " + frame[0] + "," + frame[1], "use_on_block", params));
            }
            List<String> lines = Collections.synchronizedList(new ArrayList<>());
            ConfinedWorkClientGameTest.runProcess(context, "--plan", plan.toString(), 20 * 240, lines);
            for (String line : lines) {
                JsonObject result = JsonParser.parseString(line).getAsJsonObject().getAsJsonObject("result");
                System.out.println("END_FRAMES step " + brief(result));
                check(result.get("success").getAsBoolean(), "a fill failed: " + brief(result));
            }
            check(lines.size() == 4, "the fills stopped early: " + lines.size());
            context.waitTicks(10);
            for (int x = 0; x < 3; x++) for (int z = 0; z < 3; z++) {
                String made = block(server, new BlockPos(x, y, z));
                check(made.equals("end_portal"), "the portal did not open at " + x + "," + z + ": " + made);
            }
            int left = context.computeOnClient(client -> client.player.getInventory().countItem(net.minecraft.world.item.Items.ENDER_EYE));
            check(left == 2, "filling four frames used " + (6 - left) + " eyes");

            JsonObject enter = new JsonObject();
            enter.add("pos", cells(1, y, 1));
            enter.addProperty("radius", 0);
            JsonObject entered = ConfinedWorkClientGameTest.runProcess(context, "move_to", enter.toString(), 20 * 90, null);
            System.out.println("END_FRAMES enter " + brief(entered));
            context.waitFor(client -> client.level != null && client.level.dimension() == Level.END, 400);
            check(entered.get("success").getAsBoolean(), "move_to the portal did not succeed: " + brief(entered));
            System.out.println("END_FRAMES PASS in the End");
        }
    }

    private static void removeSpawners(TestServerContext server, int ax, int az, int bx, int bz) {
        server.runCommand("setblock " + (ax + 3) + " " + (SKY - 6) + " " + (az + 3) + " minecraft:air");
        server.runCommand("setblock " + (bx + 3) + " " + (SKY - 6) + " " + (bz + 3) + " minecraft:air");
    }

    private static void frame(TestServerContext server, int x, int y, int z, String facing, List<int[]> missing) {
        boolean eye = missing.stream().noneMatch(m -> m[0] == x && m[1] == z);
        server.runCommand("setblock " + x + " " + y + " " + z + " minecraft:end_portal_frame[facing=" + facing + ",eye=" + eye + "]");
    }

    /** Eye items the server holds within reach of a throw from (x, z), on the landing or below it. */
    private static int eyeItems(TestServerContext server, int x, int z) {
        return server.computeOnServer(s -> s.overworld().getEntitiesOfClass(ItemEntity.class,
                new AABB(x - 24, -64, z - 24, x + 25, SKY + 40, z + 25),
                item -> item.getItem().is(net.minecraft.world.item.Items.ENDER_EYE))
            .stream().mapToInt(item -> item.getItem().getCount()).sum());
    }

    private static double angle(JsonObject thrown, BlockPos target) {
        JsonArray from = thrown.getAsJsonArray("throw_position");
        double tx = target.getX() - from.get(0).getAsDouble(), tz = target.getZ() - from.get(2).getAsDouble();
        double length = Math.hypot(tx, tz);
        JsonArray toward = new JsonArray();
        toward.add(tx / length);
        toward.add(tz / length);
        return Math.toDegrees(Math.acos(Math.max(-1, Math.min(1, dot(thrown.getAsJsonArray("direction"), toward)))));
    }

    private static double dot(JsonArray a, JsonArray b) {
        return a.get(0).getAsDouble() * b.get(0).getAsDouble() + a.get(1).getAsDouble() * b.get(1).getAsDouble();
    }

    private static JsonObject step(String label, String tool, JsonObject params) {
        JsonObject out = new JsonObject();
        out.addProperty("label", label);
        out.addProperty("group", "stage3");
        out.addProperty("tool", tool);
        out.add("params", params);
        return out;
    }

    private static String brief(JsonObject result) {
        String text = result.toString();
        return text.substring(0, Math.min(1500, text.length()));
    }

    private static JsonObject object(String key, String value) {
        JsonObject out = new JsonObject();
        out.addProperty(key, value);
        return out;
    }

    private static JsonArray strings(String... values) {
        JsonArray out = new JsonArray();
        for (String value : values) out.add(value);
        return out;
    }

    private static JsonArray cells(int x, int y, int z) {
        JsonArray out = new JsonArray();
        out.add(x); out.add(y); out.add(z);
        return out;
    }

    private static String block(TestServerContext server, BlockPos pos) {
        return server.computeOnServer(s -> BuiltInRegistries.BLOCK.getKey(s.overworld().getBlockState(pos).getBlock()).getPath());
    }

    private static String fill(int x1, int y1, int z1, int x2, int y2, int z2, String block) {
        return "fill " + x1 + " " + y1 + " " + z1 + " " + x2 + " " + y2 + " " + z2 + " minecraft:" + block;
    }

    private static JsonArray observedDirection(ClientGameTestContext context, BodyIpc body, String type) {
        JsonArray first = null, last = null;
        for (int tick = 0; tick < 20; tick++) {
            JsonObject state = body.state();
            for (var value : state.getAsJsonArray("entities")) {
                JsonObject entity = value.getAsJsonObject();
                if (!type.equals(entity.get("type").getAsString())) continue;
                if (first == null) first = entity.getAsJsonArray("pos").deepCopy();
                last = entity.getAsJsonArray("pos").deepCopy();
            }
            context.waitTick();
        }
        check(first != null && last != null, "no new " + type + " entity was observed; removing "
            + "`entities.add(observed)` from MineBotClientBody's nearby-entity snapshot should fail this case");
        double dx = last.get(0).getAsDouble() - first.get(0).getAsDouble();
        double dz = last.get(2).getAsDouble() - first.get(2).getAsDouble();
        double length = Math.hypot(dx, dz);
        check(length > 0, type + " horizontal path had zero length");
        JsonArray direction = new JsonArray();
        direction.add(dx / length);
        direction.add(dz / length);
        return direction;
    }

    private static void assertDirection(JsonArray direction, double[] targetVector) {
        check(targetVector != null && targetVector.length == 2,
            "server stronghold-directed eye entity was not observed");
        double dot = direction.get(0).getAsDouble() * targetVector[0]
            + direction.get(1).getAsDouble() * targetVector[1];
        double length = Math.hypot(targetVector[0], targetVector[1]);
        double angle = Math.toDegrees(Math.acos(Math.max(-1, Math.min(1, dot / length))));
        check(angle <= 5.0,
            String.format(Locale.ROOT, "eye direction differs from server stronghold lookup by %.2f degrees: %s", angle, direction));
    }

    private static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
}
