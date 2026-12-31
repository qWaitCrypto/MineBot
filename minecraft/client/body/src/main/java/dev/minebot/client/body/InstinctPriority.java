package dev.minebot.client.body;

import net.minecraft.core.BlockPos;
import net.minecraft.world.phys.Vec3;

import java.util.Collection;
import java.util.List;
import java.util.Locale;
import java.util.function.Predicate;

/**
 * Pure priority and preemption rules for the Body's survival instincts.
 * Lethal survival needs (including SURFACE) strictly outrank AVERT_BLOW, and
 * a need suppressed by the currently running command must never mask lower
 * priority needs that the running command does not handle.
 */
final class InstinctPriority {
    private InstinctPriority() {}

    // Only defer the takeover for the tail of an actual bite. Keep a
    // defensive step and one tick of slack before even the first hit.
    static boolean finishBite(int remaining, double firstTicks, int defenceTicks) {
        return remaining >= 0 && remaining <= defenceTicks && Double.isFinite(firstTicks)
            && remaining + defenceTicks + 1 <= firstTicks;
    }

    static long reviewBlow(long now, Kind need) {
        return need == Kind.AVERT_BLOW ? now + need.budgetTicks : now;
    }

    static boolean corneredStrike(String motion, String way, float charge, double distanceSqr, double reach) {
        return "hold".equals(motion) && "melee".equals(way) && charge >= 1.0f && distanceSqr <= reach * reach;
    }

    static boolean ownsShield(Kind kind, String act, boolean usingShield) {
        return kind == Kind.AVERT_BLOW && "shield".equals(act) && usingShield;
    }

    /**
     * How long the Body needs to be given another act and have it take
     * effect, in ticks: the choose-and-act loop's own latency.
     */
    static final int CHOOSE_AND_ACT_TICKS = 30;

    // Leave time for another route when the first walk is still taking
    // damage in its starting cell. Never shorten a jump or a pillar.
    static boolean stalledEscape(long ticks, BlockPos start, BlockPos feet, boolean grounded,
                                 boolean rising, double healthLost) {
        return ticks >= CHOOSE_AND_ACT_TICKS && grounded && !rising && healthLost > 0 && start.equals(feet);
    }

    static boolean allowEscapeHandoff(long age, BlockPos from, BlockPos to, BlockPos feet) {
        return age >= 0 && age < CHOOSE_AND_ACT_TICKS && from.equals(to) && to.equals(feet);
    }

    /** Straight down in air. The projectile starts just below the eye,
     * inherits the player's movement and has its own gravity and drag.
     * Wait for a short throw with at least one tick to spare. */
    static boolean pearlCanLandFirst(double drop, double eyeHeight, double downward, double gravity) {
        return pearlTicks(drop, eyeHeight, downward, gravity, 1.5) > 0;
    }

    private static int pearlTicks(double drop, double eyeHeight, double downward, double gravity, double vertical) {
        double pearl = drop + eyeHeight - 0.1, speed = vertical + downward;
        for (int i = 0; i < CHOOSE_AND_ACT_TICKS && drop > 0; i++) {
            speed = (speed + 0.03) * 0.99;
            pearl -= speed;
            drop -= downward;
            downward = (downward + gravity) * 0.98;
            if (pearl <= 0) return drop > downward ? i + 1 : 0;
        }
        return 0;
    }

    /** Bias a downward throw toward open floor. It inherits the thrower's
     * sideways motion. Never trade away the tick of lead needed to land. */
    static Vec3 pearlAim(Vec3 delta, Vec3 motion, double eyeHeight, double gravity) {
        Vec3 down = new Vec3(0, -1, 0);
        int ticks = pearlTicks(-delta.y, eyeHeight, -motion.y, gravity, 1.5);
        if (ticks == 0) return down;
        double travel = 0.99 * (1 - Math.pow(0.99, ticks)) / 0.01;
        double x = delta.x / travel - motion.x, z = delta.z / travel - motion.z;
        double vertical = Math.sqrt(Math.max(0, 1.5 * 1.5 - x * x - z * z));
        if (vertical <= 0 || pearlTicks(-delta.y, eyeHeight, -motion.y, gravity, vertical) == 0) return down;
        return new Vec3(x, -vertical, z);
    }

    private enum Edit { NONE, DIG, RISE }

    enum Kind {
        CUSHION("cushionFall", 120, true, Edit.NONE),
        DIG_OUT("digOut", 200, true, Edit.DIG),
        LEAVE_LAVA("leaveLava", 240, true, Edit.RISE),
        SURFACE(null, 400, true, Edit.DIG),
        AVERT_BLOW("engageEntity", 2 * CHOOSE_AND_ACT_TICKS, true, Edit.NONE),
        LEAVE_HURT(null, 60, false, Edit.RISE);

        final String command;
        final int budgetTicks;
        final boolean lethal;

        private final Edit edit;

        Kind(String command, int budgetTicks, boolean lethal, Edit edit) {
            this.edit = edit;
            this.command = command;
            this.budgetTicks = budgetTicks;
            this.lethal = lethal;
        }

        String key() {
            return name().toLowerCase(Locale.ROOT);
        }
    }

    static final List<Kind> ORDER = List.of(
        Kind.CUSHION,
        Kind.DIG_OUT,
        Kind.LEAVE_LAVA,
        Kind.SURFACE,
        Kind.AVERT_BLOW,
        Kind.LEAVE_HURT
    );

    static boolean isSuppressed(Kind kind, String activeRunKind) {
        return activeRunKind != null && kind.command != null && activeRunKind.equals(kind.command);
    }

    /** A ready fight handles both defence and counterattacks. Finish recovery
     * from knockback before turning over the movement keys. */
    static boolean handToFight(Kind active, String command, String style, boolean supported, boolean recovering) {
        return active == Kind.AVERT_BLOW && isSuppressed(active, command)
            && "fight".equals(style) && supported && !recovering;
    }

    // An unshielded retreat from a lethal group must not become a chase
    // after one attacker. avertTick can still strike or step as exposure changes.
    static boolean keepGroupDefense(String act, int attackers, boolean lethal, boolean shieldAvailable) {
        return lethal && attackers > 1 && !shieldAvailable && ("back".equals(act) || "leave".equals(act));
    }

    static Kind select(Predicate<Kind> isActive, String activeRunKind, boolean lethalOnly, boolean skipSuppressed) {
        for (Kind kind : ORDER) {
            if (lethalOnly && !kind.lethal) continue;
            if (skipSuppressed && isSuppressed(kind, activeRunKind)) continue;
            if (isActive.test(kind)) return kind;
        }
        return null;
    }

    static Kind select(Collection<Kind> activeNeeds, String activeRunKind, boolean lethalOnly, boolean skipSuppressed) {
        return select(activeNeeds::contains, activeRunKind, lethalOnly, skipSuppressed);
    }

    /** The hands are available for a single strike, never for waiting for a projectile to get close. */
    static boolean canDeflect(Kind active, double distanceSquared, double reach, boolean guardingAnotherShot) {
        return (active == Kind.AVERT_BLOW || active == Kind.LEAVE_HURT)
            && !guardingAnotherShot && distanceSquared <= reach * reach;
    }

    /** After a blow, compare coasting with a normal forward press in each of eight directions.
     * A protected or unknown landing leaves the keys alone. Recheck every tick while correcting. */
    static Vec3 airStep(Vec3 velocity, double life, java.util.function.ToDoubleFunction<Vec3> cost) {
        if (!(cost.applyAsDouble(Vec3.ZERO) >= life)) return null;
        // Axis-aligned corrections can recover a narrow edge without braking
        // the component along it. Try the two axes against the push first.
        double x = Math.copySign(1.0, -velocity.x), z = Math.copySign(1.0, -velocity.z);
        double best = life;
        Vec3 step = null;
        // Normal air acceleration and keyboard input damping.
        for (Vec3 direction : List.of(new Vec3(x, 0, 0), new Vec3(0, 0, z), new Vec3(x, 0, z),
                new Vec3(-x, 0, z), new Vec3(x, 0, -z), new Vec3(-x, 0, 0), new Vec3(0, 0, -z), new Vec3(-x, 0, -z))) {
            Vec3 press = direction.normalize().scale(0.02 * 0.98);
            double harm = cost.applyAsDouble(press);
            if (harm < best) {
                best = harm;
                step = press;
                if (harm == 0) break;
            }
        }
        return step;
    }

    /** A path discovered on firm ground can be sneaked along if no step cuts a corner or changes level. */
    static boolean levelFooting(java.util.Map<BlockPos, BlockPos> parents, BlockPos origin, BlockPos at) {
        while (!at.equals(origin)) {
            BlockPos from = parents.get(at);
            if (from == null || from.getY() != at.getY() || from.distManhattan(at) != 1) return false;
            at = from;
        }
        return true;
    }

    /** A paused shaft's permissions are neither needed nor sufficient for an emergency edit. */
    static boolean ownsEdit(Kind active, BlockPos pos, boolean breaking, BlockPos digTarget, BlockPos riseTarget) {
        return switch (active.edit) {
            case DIG -> breaking && pos.equals(digTarget);
            case RISE -> !breaking && pos.equals(riseTarget);
            case NONE -> false;
        };
    }

    static boolean shouldPreempt(Kind active, Kind candidate) {
        if (active == null || candidate == null) return false;
        if (!active.lethal) return candidate.lethal;
        return candidate.lethal && ORDER.indexOf(candidate) < ORDER.indexOf(active);
    }
}
