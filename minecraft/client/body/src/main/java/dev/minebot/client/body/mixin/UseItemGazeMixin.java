package dev.minebot.client.body.mixin;

import dev.minebot.client.body.MineBotClientBody;
import net.minecraft.client.multiplayer.MultiPlayerGameMode;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.InteractionResult;
import net.minecraft.world.entity.player.Player;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/** The use packet carries the eyes' direction and the server takes it as the
 * player's look: drawing a bow or eating with level eyes, the Body stared an
 * enderman past the guard on movement packets. */
@Mixin(MultiPlayerGameMode.class)
public abstract class UseItemGazeMixin {
    @Inject(method = "useItem", at = @At("HEAD"))
    private void minebot$eyesOffOnUse(Player player, InteractionHand hand, CallbackInfoReturnable<InteractionResult> cir) {
        MineBotClientBody.keepEyesOffFaces(false);
    }
}
