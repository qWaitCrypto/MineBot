package dev.minebot.client.body.gametest;

import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.core.BlockPos;

import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

/** The only way into reach passes through one stone cell. */
public final class FightWallGameTest {
    private static BlockPos watched;
    private static int start, end;
    private static boolean pick;

    public static void observe(BlockPos pos, boolean destroyed) {
        if (!pos.equals(watched)) return;
        var player = net.minecraft.client.Minecraft.getInstance().player;
        if (start < 0) start = player.tickCount;
        if (destroyed) {
            end = player.tickCount;
            pick = player.getMainHandItem().is(net.minecraft.world.item.Items.IRON_PICKAXE);
        }
    }

    private static JsonObject item(String name) {
        JsonObject params = new JsonObject();
        params.addProperty("item", name);
        return params;
    }

    static void run(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty normal");
        server.runCommand("time set midnight");
        server.runCommand("tp @p 3.5 120 7.5");
        server.runCommand("fill 0 119 3 12 122 5 bedrock");
        server.runCommand("fill 1 120 4 11 121 4 air");
        server.runCommand("setblock 5 119 4 bedrock");
        server.runCommand("clear @p");
        server.runCommand("item replace entity @p hotbar.0 with iron_pickaxe");
        server.runCommand("item replace entity @p hotbar.1 with stone_sword");
        server.runCommand("tp @p 2.5 120 4.5 -90 0");
        server.runCommand("setblock 5 120 4 stone");
        server.runCommand("summon husk 9.5 120 4.5 {NoAI:1b,Health:2f,PersistenceRequired:1b}");
        BlockPos wall = new BlockPos(5, 120, 4);
        context.waitFor(c -> c.player.blockPosition().getX() == 2 && !c.level.getBlockState(wall).isAir()
            && !c.level.getEntities(c.player, c.player.getBoundingBox().inflate(10),
                 e -> e.getType() == net.minecraft.world.entity.EntityType.HUSK).isEmpty(), 150);
        JsonObject params = new JsonObject();
        String target = context.computeOnClient(c -> c.level.getEntities(c.player,
            c.player.getBoundingBox().inflate(10), e -> e.getType() == net.minecraft.world.entity.EntityType.HUSK)
            .getFirst().getStringUUID());
        params.addProperty("target_uuid", target);
        params.addProperty("style", "fight");
        params.addProperty("sweep", false);
        // The way into reach goes through the stone: the caller lets the fight break it.
        params.addProperty("allow_break", true);
        // Begin on the sword, so a switch must actually occur.
        body.primitive("selectItem", item("stone_sword"));
        context.runOnClient(c -> {
            watched = wall;
            start = end = -1;
            pick = false;
        });
        JsonObject terminal = body.command("engageEntity", params, 380);
        context.runOnClient(c -> {
            watched = null;
            check(c.level.getBlockState(wall).isAir(), "wall is still present");
        });
        int attacks = terminal.has("attacks") ? terminal.get("attacks").getAsInt() : 0;
        String measurement = "ticks=" + (start < 0 || end < 0 ? "unknown" : end - start) + " pick=" + pick + " attacks=" + attacks
            + " reason=" + terminal.get("reason");
        System.out.println("MINEBOT_FIGHT_WALL " + measurement);
        // Vanilla iron pick breaks stone in eight ticks, allow two ticks of sampling skew.
        check(pick && start >= 0 && end > start && end - start <= 10 && attacks > 0
            && "killed".equals(terminal.get("reason").getAsString()), "wall fight " + measurement);
    }
}
