package dev.minebot.client.body.mixin;

import net.minecraft.world.entity.projectile.FishingHook;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.gen.Accessor;

/** Whether a fish is on the line, as the client hears it from the server. */
@Mixin(FishingHook.class)
public interface FishingHookAccessor {
    @Accessor("biting") boolean minebot$biting();
}
