package dev.minebot.client.body.mixin;

import dev.minebot.client.body.MineBotClientBody;
import net.minecraft.client.multiplayer.ClientPacketListener;
import net.minecraft.network.protocol.game.ClientboundAddEntityPacket;
import net.minecraft.network.protocol.game.ClientboundSetEntityDataPacket;
import net.minecraft.network.protocol.game.ClientboundTakeItemEntityPacket;
import net.minecraft.network.protocol.game.ClientboundBlockUpdatePacket;
import net.minecraft.network.protocol.game.ClientboundSectionBlocksUpdatePacket;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/** Observe server entity and block receipts after the client applies them. */
@Mixin(ClientPacketListener.class)
public abstract class ItemPickupMixin {
    @Inject(method = "handleAddEntity", at = @At("TAIL"))
    private void minebot$itemSpawn(ClientboundAddEntityPacket packet, CallbackInfo ci) {
        MineBotClientBody.observeItemSpawn(packet.getId());
    }

    @Inject(method = "handleSetEntityData", at = @At("TAIL"))
    private void minebot$itemData(ClientboundSetEntityDataPacket packet, CallbackInfo ci) {
        MineBotClientBody.observeItemData(packet.id());
    }

    // Observe the recipient/count before vanilla removes the drop.
    @Inject(method = "handleTakeItemEntity", at = @At(value = "INVOKE",
        target = "Lnet/minecraft/client/multiplayer/ClientLevel;getEntity(I)Lnet/minecraft/world/entity/Entity;",
        ordinal = 0))
    private void minebot$pickupReceipt(ClientboundTakeItemEntityPacket packet, CallbackInfo ci) {
        MineBotClientBody.observePickup(packet.getItemId(), packet.getPlayerId(), packet.getAmount());
    }

    @Inject(method = "handleBlockUpdate", at = @At("TAIL"))
    private void minebot$blockReceipt(ClientboundBlockUpdatePacket packet, CallbackInfo ci) {
        MineBotClientBody.observeBlockUpdate(packet.getPos(), packet.getBlockState());
    }

    @Inject(method = "handleChunkBlocksUpdate", at = @At("TAIL"))
    private void minebot$sectionReceipt(ClientboundSectionBlocksUpdatePacket packet, CallbackInfo ci) {
        packet.runUpdates(MineBotClientBody::observeBlockUpdate);
    }
}
