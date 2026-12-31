package dev.minebot.client.body;

import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class ImpactVelocityTest {
    @Test void directHitOnJumpOrDescentKeepsVerticalMotionBeforeBlast() {
        Vec3 push = new Vec3(1, 0, 0);
        Vec3 kick = new Vec3(0.1, 0.25, 0);
        for (double y : new double[] {0.32, -0.43}) {
            Vec3 result = Exposure.impactVelocity(new Vec3(0.2, y, -0.4), push, 0.4, kick, true);
            assertEquals(0.6, result.x, 1e-8);
            assertEquals(y + 0.25, result.y, 1e-8);
            assertEquals(-0.2, result.z, 1e-8);
        }
        assertEquals(0.61, Exposure.impactVelocity(new Vec3(0, -0.08, 0), push, 0.4, kick, false).y, 1e-8);
    }
}
