package dev.minebot.client.body;

import net.minecraft.core.BlockPos;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

class PearlReturnTest {
    private static void hits(Vec3 from, Vec3 inherited, BlockPos stand, int budget) {
        Vec3 target = Vec3.atBottomCenterOf(stand);
        Vec3 aim = PearlReturn.aim(target.subtract(from), inherited, budget);
        assertNotNull(aim);
        assertEquals(1.5, aim.length(), 1e-8);
        Vec3 velocity = inherited.add(aim);
        for (int i = 0; i < budget; i++) {
            velocity = velocity.add(0, -0.03, 0).scale(0.99);
            Vec3 next = from.add(velocity);
            if (next.y <= target.y) {
                Vec3 contact = from.lerp(next, (target.y - from.y) / velocity.y);
                assertEquals(0, contact.distanceTo(target), 0.01);
                return;
            }
            from = next;
        }
        fail("missed the island");
    }

    @Test
    void canStillReturnAfterSelectingThePearlDuringTheLaunch() {
        hits(new Vec3(104.24, 72.65 + 1.52, -51.7), new Vec3(.38, -.35, .17),
            new BlockPos(80, 54, -22), PearlReturn.timeLeft(72.65 + 64, -.42, .08));
    }

    @Test
    void canReturnToALateralLedgeWithoutKnockback() {
        hits(new Vec3(526.5, 75.17, 53.5), Vec3.ZERO, new BlockPos(526, 57, 23), 50);
    }

    @Test
    void noThrowWhenTooLateOrTooFar() {
        int urgent = PearlReturn.timeLeft(5, -2, .08);
        assertNull(PearlReturn.aim(new Vec3(10, -5, 0), Vec3.ZERO, urgent));
        assertNull(PearlReturn.aim(new Vec3(-75, -18, 0), Vec3.ZERO, 62));
        assertNull(PearlReturn.aim(new Vec3(-30, -18, 0), new Vec3(.3, -1.5, .1), 62));
    }

    @Test
    void edgeOrUnknownShoulderIsNotALandingPatch() {
        BlockPos feet = new BlockPos(1, 5, 7);
        assertTrue(PearlReturn.supported(feet, p -> p.getX() >= 0));
        assertFalse(PearlReturn.supported(feet, p -> p.getX() > 0));
        assertFalse(PearlReturn.supported(feet, p -> !p.equals(feet.north().east())));
    }
}
