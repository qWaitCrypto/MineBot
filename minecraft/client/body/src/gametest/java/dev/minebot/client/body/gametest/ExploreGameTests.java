package dev.minebot.client.body.gametest;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.level.levelgen.Heightmap;

import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

/**
 * The frontier search (exploreFrontier) on the test world's flat ground, far
 * from the arena: a target placed past perception is found by walking, and a
 * search with nothing to find ends on its budget with coverage by direction.
 * A mooshroom and an emerald block, because the flat plains spawn neither.
 */
final class ExploreGameTests {
    private ExploreGameTests() {}

    static void run(ClientGameTestContext context, TestServerContext server, BodyIpc body, String only) {
        server.runCommand("difficulty peaceful");
        server.runCommand("time set day");
        if (only.equals("exploreFindsFarEntity") || only.equals("exploreAll")) findsFarEntity(context, server, body);
        if (only.equals("exploreFindsFarBlock") || only.equals("exploreAll")) findsFarBlock(context, server, body);
        if (only.equals("exploreEndsOnBudget") || only.equals("exploreAll")) endsOnBudget(context, server, body);
    }

    private static void findsFarEntity(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = ground(server, 4000, 4000);
        BlockPos target = ground(server, 4200, 4008);
        server.runCommand("summon minecraft:mooshroom " + (target.getX() + 0.5) + " " + target.getY() + " "
            + (target.getZ() + 0.5) + " {NoAI:1b,PersistenceRequired:1b}");
        stand(context, server, start);
        check(!context.computeOnClient(client -> seen(client, "mooshroom")), "the mooshroom was in perception at the start");
        JsonObject params = new JsonObject();
        params.add("entity_targets", names("mooshroom"));
        params.addProperty("direction", "east");
        params.addProperty("max_distance", 600);
        JsonObject terminal = search(body, params, 4800);
        JsonObject explore = terminal.getAsJsonObject("explore");
        check("completed".equals(text(terminal, "status")) && "found".equals(text(terminal, "reason")),
            "the search did not find the mooshroom: " + summary(terminal));
        JsonObject match = explore.getAsJsonObject("match");
        JsonArray pos = match.getAsJsonArray("pos");
        check("entity".equals(text(match, "kind")) && "mooshroom".equals(text(match, "name"))
            && Math.abs(pos.get(0).getAsInt() - target.getX()) <= 2 && Math.abs(pos.get(2).getAsInt() - target.getZ()) <= 2,
            "the match is not the mooshroom at " + target + ": " + match);
        check(direction(explore, "east").get("new").getAsInt() > 0, "no new ground east: " + summary(terminal));
        check(explore.get("walked").getAsDouble() >= 100, "found without walking: " + summary(terminal));
        System.out.println("MINEBOT_EXPLORE PASS exploreFindsFarEntity " + summary(terminal));
        server.runCommand("kill @e[type=minecraft:mooshroom]");
    }

    private static void findsFarBlock(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = ground(server, 6000, 4000);
        BlockPos target = ground(server, 6008, 4220).below();
        server.runCommand("setblock " + target.getX() + " " + target.getY() + " " + target.getZ() + " minecraft:emerald_block");
        stand(context, server, start);
        JsonObject params = new JsonObject();
        params.add("block_targets", names("emerald_block"));
        params.addProperty("direction", "south");
        params.addProperty("max_distance", 600);
        JsonObject terminal = search(body, params, 4800);
        check("completed".equals(text(terminal, "status")) && "found".equals(text(terminal, "reason")),
            "the search did not find the emerald block: " + summary(terminal));
        JsonObject match = terminal.getAsJsonObject("explore").getAsJsonObject("match");
        JsonArray pos = match.getAsJsonArray("pos");
        check("block".equals(text(match, "kind")) && pos.get(0).getAsInt() == target.getX()
            && pos.get(1).getAsInt() == target.getY() && pos.get(2).getAsInt() == target.getZ(),
            "the match is not the block at " + target + ": " + match);
        System.out.println("MINEBOT_EXPLORE PASS exploreFindsFarBlock " + summary(terminal));
    }

    /** Nothing to find: the budget ends it, and ground east that an earlier search saw is not walked again. */
    private static void endsOnBudget(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        BlockPos start = ground(server, -4000, 4000);
        stand(context, server, start);
        JsonArray seen = new JsonArray();
        int cx = start.getX() >> 4, cz = start.getZ() >> 4;
        for (int x = cx + 1; x <= cx + 12; x++) {
            for (int z = cz - 8; z <= cz + 8; z++) {
                JsonArray cell = new JsonArray();
                cell.add(x); cell.add(z);
                seen.add(cell);
            }
        }
        JsonObject params = new JsonObject();
        params.add("entity_targets", names("panda"));
        params.add("seen", seen);
        JsonObject terminal = search(body, params, 600);
        JsonObject explore = terminal.getAsJsonObject("explore");
        check("failed".equals(text(terminal, "status")) && "budget_spent".equals(text(terminal, "reason")),
            "the search did not end on its budget: " + summary(terminal));
        int fresh = 0;
        for (String name : new String[] {"east", "southeast", "south", "southwest", "west", "northwest", "north", "northeast"}) {
            fresh += direction(explore, name).get("new").getAsInt();
        }
        check(fresh > 0 && explore.get("walked").getAsDouble() > 30, "the search did not walk to new ground: " + summary(terminal));
        check(direction(explore, "east").get("seen_before").getAsInt() > 0, "the seen cells were not counted: " + summary(terminal));
        double endX = context.computeOnClient(client -> client.player.getX());
        check(endX < start.getX() + 40, "the search walked into ground seen before (x " + endX + "): " + summary(terminal));
        System.out.println("MINEBOT_EXPLORE PASS exploreEndsOnBudget " + summary(terminal));
    }

    private static JsonObject search(BodyIpc body, JsonObject params, int ticks) {
        String id = body.startCommand("exploreFrontier", params, ticks);
        return body.terminal(id, ticks + 200, () -> {});
    }

    /** The standing cell on top of the ground at x, z, generated now and kept loaded. */
    private static BlockPos ground(TestServerContext server, int x, int z) {
        server.runCommand("forceload add " + x + " " + z);
        int y = server.computeOnServer(s -> {
            s.overworld().getChunk(x >> 4, z >> 4);
            return s.overworld().getHeight(Heightmap.Types.MOTION_BLOCKING, x, z);
        });
        return new BlockPos(x, y, z);
    }

    private static void stand(ClientGameTestContext context, TestServerContext server, BlockPos at) {
        server.runCommand("tp @p " + (at.getX() + 0.5) + " " + at.getY() + " " + (at.getZ() + 0.5));
        context.waitFor(client -> client.player.onGround() && Math.abs(client.player.getX() - at.getX() - 0.5) < 1
            && client.level.hasChunk(at.getX() >> 4, at.getZ() >> 4), 400);
        context.waitTicks(60);
    }

    private static boolean seen(net.minecraft.client.Minecraft client, String kind) {
        for (var entity : client.level.entitiesForRendering()) {
            if (BuiltInRegistries.ENTITY_TYPE.getKey(entity.getType()).getPath().equals(kind)) return true;
        }
        return false;
    }

    private static JsonObject direction(JsonObject explore, String name) {
        return explore.getAsJsonObject("by_direction").getAsJsonObject(name);
    }

    private static JsonArray names(String name) {
        JsonArray out = new JsonArray();
        out.add(name);
        return out;
    }

    private static String text(JsonObject object, String key) {
        return object.has(key) && object.get(key).isJsonPrimitive() ? object.get(key).getAsString() : "";
    }

    private static String summary(JsonObject terminal) {
        JsonObject explore = terminal.has("explore") ? terminal.getAsJsonObject("explore").deepCopy() : new JsonObject();
        explore.remove("seen_cells");
        explore.remove("blocked_cells");
        return "status=" + text(terminal, "status") + " reason=" + text(terminal, "reason")
            + " elapsed_ms=" + text(terminal, "elapsed_ms") + " explore=" + explore;
    }
}
