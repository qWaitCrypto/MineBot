package dev.minebot.client.body.mixin;

import baritone.api.BaritoneAPI;
import baritone.api.pathing.movement.ActionCosts;
import dev.minebot.client.body.MineBotClientBody;
import net.minecraft.core.BlockPos;
import net.minecraft.world.level.block.state.BlockState;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/** A protected cell can be an opening or a fluid, even if nothing needs breaking. */
@Mixin(targets = "baritone.pathing.movement.CalculationContext", remap = false)
public abstract class WalkPlacementCostMixin {
    @Inject(method = "costOfPlacingAt", at = @At("HEAD"), cancellable = true)
    private void minebot$keepCell(int x, int y, int z, BlockState state, CallbackInfoReturnable<Double> cir) {
        var protectedCells = BaritoneAPI.getSettings().blocksToDisallowBreakingAt;
        if (!protectedCells.isEmpty() && protectedCells.contains(new BlockPos(x, y, z))) {
            cir.setReturnValue(ActionCosts.COST_INF);
        }
    }

    @Inject(method = "costOfPlacingAt", at = @At("RETURN"), cancellable = true)
    private void minebot$preferKeepingSource(int x, int y, int z, BlockState state, CallbackInfoReturnable<Double> cir) {
        if (state != null && state.getFluidState().isSource()) {
            double cost = cir.getReturnValue();
            double adjusted = MineBotClientBody.POURED_SOURCES.placementCost(x, y, z, cost);
            if (adjusted != cost) cir.setReturnValue(adjusted);
        }
    }
}
