package dev.minebot.client.body.gametest.mixin;

import dev.minebot.client.body.gametest.FightWallGameTest;
import net.minecraft.client.multiplayer.MultiPlayerGameMode;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/** Read actual mining calls, including ones between two test-thread samples. */
@Mixin(MultiPlayerGameMode.class)
public abstract class WallDigMixin {
    @Inject(method = {"startDestroyBlock", "continueDestroyBlock"}, at = @At("HEAD"))
    private void wall$start(BlockPos pos, Direction direction, CallbackInfoReturnable<Boolean> ci) {
        FightWallGameTest.observe(pos, false);
    }

    @Inject(method = "destroyBlock", at = @At("HEAD"))
    private void wall$end(BlockPos pos, CallbackInfoReturnable<Boolean> ci) {
        FightWallGameTest.observe(pos, true);
    }
}
