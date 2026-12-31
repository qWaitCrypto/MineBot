package dev.minebot.client.body.mixin;

import net.minecraft.core.BlockPos;
import net.minecraft.world.level.BlockGetter;
import net.minecraft.world.level.LevelReader;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.material.Fluid;
import net.minecraft.world.level.material.FlowingFluid;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.gen.Invoker;

/** Spread distance, slope search and which blocks admit a flowing fluid. */
@Mixin(FlowingFluid.class)
public interface FlowingFluidAccessor {
    @Invoker("getDropOff") int minebot$dropOff(LevelReader level);

    @Invoker("getSlopeFindDistance") int minebot$slopeFindDistance(LevelReader level);

    @Invoker("canHoldFluid")
    static boolean minebot$canHoldFluid(BlockGetter level, BlockPos pos, BlockState state, Fluid fluid) {
        throw new AssertionError();
    }
}
