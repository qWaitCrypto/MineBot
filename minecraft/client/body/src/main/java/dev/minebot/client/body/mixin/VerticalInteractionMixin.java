package dev.minebot.client.body.mixin;

import com.llamalad7.mixinextras.injector.wrapmethod.WrapMethod;
import com.llamalad7.mixinextras.injector.wrapoperation.Operation;
import dev.minebot.client.body.MineBotClientBody;
import net.minecraft.client.Minecraft;
import net.minecraft.client.multiplayer.MultiPlayerGameMode;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.InteractionResult;
import net.minecraft.world.item.BlockItem;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.phys.BlockHitResult;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/** Bound upstream vertical break/place before any prediction or packet is sent. */
@Mixin(MultiPlayerGameMode.class)
public abstract class VerticalInteractionMixin {
    @Inject(method = {"startDestroyBlock", "continueDestroyBlock"}, at = @At("HEAD"), cancellable = true)
    private void minebot$verticalBreak(BlockPos pos, Direction direction, CallbackInfoReturnable<Boolean> ci) {
        if (!MineBotClientBody.allowVerticalMutation(pos, true)) ci.setReturnValue(false);
    }

    // Baritone ray-traces independently. Match the face, not object identity,
    // then pass the vanilla pick (including its real hit point) to prediction.
    @WrapMethod(method = "useItemOn")
    private InteractionResult minebot$verticalPlace(LocalPlayer player, InteractionHand hand, BlockHitResult hit,
                                                    Operation<InteractionResult> original) {
        if (player.getItemInHand(hand).getItem() instanceof BlockItem) {
            Minecraft client = Minecraft.getInstance();
            if (MineBotClientBody.STRICT_PLACEMENT) {
                if (!(client.hitResult instanceof BlockHitResult actual)
                    || !MineBotClientBody.sameFace(actual, hit)
                    || !player.isWithinBlockInteractionRange(actual.getBlockPos(), 0)) return InteractionResult.FAIL;
                hit = actual;
            }
            BlockPos pos = hit.getBlockPos();
            if (!client.level.getBlockState(pos).canBeReplaced()) pos = pos.relative(hit.getDirection());
            if (!MineBotClientBody.allowVerticalMutation(pos)) return InteractionResult.FAIL;
        }
        return original.call(player, hand, hit);
    }

    @Inject(method = "useItem", at = @At("HEAD"), cancellable = true)
    private void minebot$crossbowShot(Player player, InteractionHand hand,
                                    CallbackInfoReturnable<InteractionResult> ci) {
        if (hand == InteractionHand.MAIN_HAND && !MineBotClientBody.observeCrossbowUse()) {
            ci.setReturnValue(InteractionResult.FAIL);
        }
    }
}
