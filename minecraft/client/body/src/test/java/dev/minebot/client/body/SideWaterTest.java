package dev.minebot.client.body;

import java.util.List;
import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;
import static dev.minebot.client.body.MineBotClientBody.shallowSideWater;
import static org.junit.jupiter.api.Assertions.*;

class SideWaterTest {
    @Test void singleTargetWithDryHeadAndStableFloorOnly() {
        BlockPos f = new BlockPos(137, 174, 128);
        var side = List.of(f.west());
        assertTrue(shallowSideWater("mineBlock", f, f, side, true, true, true));
        assertTrue(shallowSideWater("collectBlock", f, f, List.of(f.east(), f.north()), true, true, true));
        for (String kind : List.of("digDown", "navigate", "ascend"))
            assertFalse(shallowSideWater(kind, f, f, side, true, true, true));
        assertFalse(shallowSideWater("mineBlock", f.east(), f, side, true, true, true));
        assertFalse(shallowSideWater("mineBlock", f, f, side, false, true, true));
        assertFalse(shallowSideWater("mineBlock", f, f, side, true, false, true));
        assertFalse(shallowSideWater("mineBlock", f, f, side, true, true, false));
        for (BlockPos liquid : List.of(f, f.below(), f.below(3), f.above()))
            assertFalse(shallowSideWater("mineBlock", f, f, List.of(f.west(), liquid), true, true, true));
    }
}
