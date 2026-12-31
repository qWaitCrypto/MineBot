package dev.minebot.client.body.gametest;

import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

final class HandWalkGameTest {
    static void run(ClientGameTestContext ctx, TestServerContext server) {
        server.runCommand("difficulty normal");
        server.runCommand("fill 0 119 0 27 124 8 obsidian hollow");
        try (BodyIpc ipc = BodyIpc.connect(ctx)) {
            for (String trial : new String[]{"meal", "step", "wall", "counter"}) {
                boolean counter = trial.equals("counter"), wall = trial.equals("wall");
                server.runCommand("clear @p");
                String item = counter ? "diamond_sword" : "cooked_beef";
                server.runCommand("item replace entity @p weapon.mainhand with " + item);
                server.runCommand(wall ? "tp @p 24.5 120 4.5 90 0" : "tp @p 3.5 120 4.5 -90 0");
                server.runOnServer(s -> {
                    var p = s.getPlayerList().getPlayers().getFirst();
                    p.getFoodData().setFoodLevel(12);
                    p.getFoodData().setSaturation(0);
                });
                ctx.waitFor(c -> (wall ? c.player.getX() > 24 : c.player.getX() < 4) && c.player.onGround() && c.player.getFoodData().getFoodLevel()==12, 200);
                String walk;
                if (trial.equals("step")) {
                    var step = new JsonObject();
                    var target = new com.google.gson.JsonArray();
                    target.add(13);
                    target.add(120);
                    target.add(4);
                    step.add("target", target);
                    step.addProperty("sampled_ground", true);
                    walk = ipc.startCommand("stepTo", step, 200);
                } else walk = ipc.startNear(wall ? 3 : 24,120,4,0,300);
                ctx.waitFor(c -> wall ? c.player.getX() < 21 : c.player.getX() > 7, 180);
                ipc.cancel(walk);
                ipc.terminal(walk, 100, () -> {});
                double start = ctx.computeOnClient(c -> c.player.getX());
                int barrier = (int)start - 2;
                if (wall) {
                    server.runCommand("fill "+barrier+" 120 1 "+barrier+" 121 7 bedrock");
                    ctx.waitFor(c -> !c.level.getBlockState(new net.minecraft.core.BlockPos(barrier,120,4)).isAir(), 80);
                }
                JsonObject params = new JsonObject();
                params.addProperty("walk_from", walk);
                if (counter) {
                    server.runCommand("execute at @p run summon zombie ~-1.9 ~ ~ {NoAI:1b,PersistenceRequired:1b}");
                    ctx.waitFor(c -> !c.level.getEntities(c.player, c.player.getBoundingBox().inflate(4),
                        e -> e.getType()==net.minecraft.world.entity.EntityType.ZOMBIE).isEmpty(), 100);
                    params.addProperty("target_type","zombie");
                    params.addProperty("style","fight");
                    params.addProperty("focus_target",true);
                    params.addProperty("sweep",false);
                } else {
                    params.addProperty("mode","continuous");
                    params.addProperty("ticks",80);
                    params.addProperty("item",item);
                }
                JsonObject result = ipc.command(counter ? "engageEntity" : "useItem",params,160);
                double progress = ctx.computeOnClient(c -> c.player.getX()) - start;
                System.out.println("HAND_WALK " + trial + " " + item + " dx=" + progress + " ticks=" + result.get("walk_input_ticks")
                    + " reason=" + result.get("reason") + " stop=" + result.get("walk_end") + " attacks=" + result.get("attacks"));
                if (wall) {
                    check(progress < 0 && start+progress > barrier+1 && result.has("walk_end")
                        && result.get("walk_end").getAsString().equals("route_changed"), "ignored obstruction " + result);
                    server.runCommand("fill "+barrier+" 120 1 "+barrier+" 121 7 air");
                } else check(progress > 1 && result.has("walk_input_ticks"), "lost the walk " + result);
                if (counter) {
                    check(result.get("attacks").getAsInt() > 0 && ctx.computeOnClient(c ->
                        !c.level.getEntities(c.player, c.player.getBoundingBox().inflate(24),
                            e -> e.getType()==net.minecraft.world.entity.EntityType.ZOMBIE && e instanceof net.minecraft.world.entity.LivingEntity z && z.getHealth()<20).isEmpty()),
                        "did not damage the zombie " + result);
                } else check(ctx.computeOnClient(c -> c.player.getFoodData().getFoodLevel()) > 12, "no food " + result);
            }
        }
    }
}
