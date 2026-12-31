package dev.minebot.client.body.mixin;

import dev.minebot.client.body.LookCapture;
import net.minecraft.client.DeltaTracker;
import net.minecraft.client.Minecraft;
import net.minecraft.client.renderer.GameRenderer;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

@Mixin(GameRenderer.class)
public abstract class LookRendererMixin {
    @Shadow @Final private Minecraft minecraft;

    @Inject(method = "extract", at = @At("HEAD"))
    private void minebot$beginLook(DeltaTracker deltaTracker, boolean renderLevel, CallbackInfo ci) {
        LookCapture.beginExtract(minecraft, renderLevel);
    }

    @Inject(method = "extract", at = @At("RETURN"))
    private void minebot$endLook(DeltaTracker deltaTracker, boolean renderLevel, CallbackInfo ci) {
        LookCapture.endExtract();
    }

    @Inject(method = "render", at = @At("RETURN"))
    private void minebot$readLook(DeltaTracker deltaTracker, boolean advanceGameTime, CallbackInfo ci) {
        LookCapture.endRender(minecraft);
    }
}
