package dev.minebot.client.body.mixin;

import dev.minebot.client.body.LookCapture;
import dev.minebot.client.body.LookViews;
import net.minecraft.client.Camera;
import net.minecraft.client.CameraType;
import net.minecraft.client.Options;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.Redirect;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/** Override the render camera's pose before the game computes its view and frustum. */
@Mixin(Camera.class)
public abstract class LookCameraMixin {
    @Shadow private float yRot;
    @Shadow private float xRot;
    @Shadow protected abstract void setRotation(float yaw, float pitch);

    @Redirect(method = "alignWithEntity", at = @At(value = "INVOKE",
        target = "Lnet/minecraft/client/Options;getCameraType()Lnet/minecraft/client/CameraType;"))
    private CameraType minebot$firstPersonForLook(Options options) {
        return LookCapture.isExtracting() ? CameraType.FIRST_PERSON : options.getCameraType();
    }

    @Inject(method = "alignWithEntity", at = @At("TAIL"))
    private void minebot$aimLookCamera(float partialTick, CallbackInfo ci) {
        LookViews.View view = LookCapture.align(yRot, xRot);
        if (view != null) setRotation(view.yaw(), view.pitch());
    }
}
