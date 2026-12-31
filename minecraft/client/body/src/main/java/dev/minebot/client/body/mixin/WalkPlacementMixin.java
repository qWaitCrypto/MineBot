package dev.minebot.client.body.mixin;

import baritone.api.BaritoneAPI;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.InteractionResult;
import net.minecraft.world.item.BlockItem;
import net.minecraft.world.item.context.BlockPlaceContext;
import net.minecraft.world.item.context.UseOnContext;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.BlockHitResult;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/** An execution-time hit may resolve to a different recipient than the planned step. */
@Mixin(targets = "baritone.utils.player.BaritonePlayerController", remap = false)
public abstract class WalkPlacementMixin {
    @Inject(method = "processRightClickBlock", at = @At("HEAD"), cancellable = true)
    private void minebot$keepRecipient(LocalPlayer player, Level world, InteractionHand hand, BlockHitResult hit,
                                       CallbackInfoReturnable<InteractionResult> cir) {
        var protectedCells = BaritoneAPI.getSettings().blocksToDisallowBreakingAt;
        if (protectedCells.isEmpty() || !(player.getItemInHand(hand).getItem() instanceof BlockItem)) return;
        var placement = new BlockPlaceContext(new UseOnContext(player, hand, hit));
        if (protectedCells.contains(placement.getClickedPos())) cir.setReturnValue(InteractionResult.FAIL);
    }
}
