package dev.minebot.client.body;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.util.Arrays;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import net.minecraft.core.component.DataComponents;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.Difficulty;
import net.minecraft.world.damagesource.DamageSource;
import net.minecraft.world.damagesource.DamageSources;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.Mob;
import net.minecraft.world.entity.NeutralMob;
import net.minecraft.world.entity.ai.attributes.AttributeSupplier;
import net.minecraft.world.entity.ai.attributes.Attributes;
import net.minecraft.world.entity.ai.attributes.DefaultAttributes;
import net.minecraft.world.entity.ai.navigation.AmphibiousPathNavigation;
import net.minecraft.world.entity.ai.navigation.FlyingPathNavigation;
import net.minecraft.world.entity.ai.navigation.GroundPathNavigation;
import net.minecraft.world.entity.ai.navigation.WaterBoundPathNavigation;
import net.minecraft.world.entity.boss.enderdragon.EndCrystal;
import net.minecraft.world.entity.boss.enderdragon.EnderDragon;
import net.minecraft.world.entity.boss.enderdragon.EnderDragonPart;
import net.minecraft.world.entity.boss.enderdragon.phases.EnderDragonPhase;
import net.minecraft.world.entity.monster.Blaze;
import net.minecraft.world.entity.monster.Creeper;
import net.minecraft.world.entity.monster.EnderMan;
import net.minecraft.world.entity.monster.Enemy;
import net.minecraft.world.entity.monster.Ghast;
import net.minecraft.world.entity.monster.MagmaCube;
import net.minecraft.world.entity.monster.RangedAttackMob;
import net.minecraft.world.entity.monster.Slime;
import net.minecraft.world.entity.projectile.Projectile;
import net.minecraft.world.entity.projectile.arrow.AbstractArrow;
import net.minecraft.world.entity.projectile.arrow.ThrownTrident;
import net.minecraft.world.entity.projectile.hurtingprojectile.AbstractHurtingProjectile;
import net.minecraft.world.entity.projectile.hurtingprojectile.DragonFireball;
import net.minecraft.world.entity.projectile.hurtingprojectile.Fireball;
import net.minecraft.world.entity.projectile.hurtingprojectile.WitherSkull;
import net.minecraft.world.entity.projectile.throwableitemprojectile.ThrownSplashPotion;
import net.minecraft.world.entity.projectile.throwableitemprojectile.ThrownLingeringPotion;
import net.minecraft.world.entity.monster.Witch;
import net.minecraft.world.entity.monster.skeleton.AbstractSkeleton;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.Items;
import net.minecraft.world.item.component.AttackRange;
import net.minecraft.world.entity.monster.ElderGuardian;
import net.minecraft.world.entity.monster.Guardian;
import net.minecraft.world.entity.monster.Phantom;
import net.minecraft.world.entity.monster.Shulker;
import net.minecraft.world.entity.monster.Vex;
import net.minecraft.world.entity.monster.Zoglin;
import net.minecraft.world.entity.monster.breeze.Breeze;
import net.minecraft.world.entity.monster.hoglin.Hoglin;
import net.minecraft.world.entity.monster.illager.Pillager;
import net.minecraft.world.entity.monster.piglin.AbstractPiglin;
import net.minecraft.world.entity.monster.skeleton.Bogged;
import net.minecraft.world.entity.monster.warden.Warden;
import net.minecraft.world.entity.monster.zombie.Drowned;
import net.minecraft.world.entity.projectile.throwableitemprojectile.AbstractThrownPotion;
import net.minecraft.world.entity.monster.piglin.Piglin;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.component.ItemAttributeModifiers;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

/**
 * What a player knows of each kind of creature, as data, and how the
 * client's synched state of a creature is read: the one table every combat
 * check of the Body reads. Kinds of creatures are named only here; the Body
 * asks what a creature does (blows itself up, keeps its distance, is angered
 * by a look) and never which one it is. No tactics live here: how far to
 * stand, when to strike or to raise the shield stay with the Body.
 */
final class Mobs {
    private Mobs() {}

    /**
     * What the game makes a kind of creature do.
     *
     * @param selfDestructs walks up to a player and blows itself up (a creeper)
     * @param destructionPower power of the blast credited to whoever destroys it, 0 for none
     * @param gazeAngers a look at its eyes angers it (an enderman); its anger
     *     shows (it screams), not at whom
     * @param keepsDistance keeps its distance and shoots: every ranged attacker
     *     of the game (skeletons, pillagers, witches), blazes, ghasts
     * @param waitsUntilAngry calm until provoked, then turns on whoever hurt it:
     *     the game's neutral mobs (zombified piglins, endermen) and piglins,
     *     which a gold-wearing player does not anger
     * @param boss one of the game's bosses or as strong as one: the dragon,
     *     the wither, an elder guardian, the warden
     * @param wingPush how far the boxes of its parts grow for the push of its
     *     wings (EnderDragon.knockBack: 4), 0 for none
     * @param throwsSplash its shots are potions that break where they land and
     *     splash four blocks around (a witch): a shield in the way stops none
     * @param flies moves through the air whatever its path finder (a ghast, a
     *     phantom, a vex, a blaze; a bee's or a parrot's flying path finder)
     * @param arenaWidePursuit can fly across its entire arena to rejoin a player after a ground run
     * @param fixed never moves from where it is (a shulker on its block face, a crystal on its pillar)
     */
    record Kind(boolean selfDestructs, double destructionPower, boolean gazeAngers, boolean keepsDistance,
                boolean waitsUntilAngry, boolean boss, double wingPush, boolean throwsSplash,
                boolean flies, boolean arenaWidePursuit, boolean fixed) {
        boolean blastsWhenDestroyed() {
            return destructionPower > 0.0;
        }
    }

    private static final Set<String> BOSSES = Set.of("ender_dragon", "wither", "elder_guardian", "warden");
    private static final ConcurrentHashMap<Class<?>, Kind> KINDS = new ConcurrentHashMap<>();

    /** The kind of any entity; one that is none of the kinds below has every property off. */
    static Kind of(Entity entity) {
        return KINDS.computeIfAbsent(entity.getClass(), cls -> kindOf(entity));
    }

    // One line per property, naming the kinds that have it; the same for every entity of a class.
    private static Kind kindOf(Entity entity) {
        return new Kind(
            entity instanceof Creeper,
            entity instanceof EndCrystal ? 6.0 : 0.0,
            entity instanceof EnderMan,
            entity instanceof RangedAttackMob || entity instanceof Blaze || entity instanceof Ghast,
            entity instanceof NeutralMob || entity instanceof Piglin,
            BOSSES.contains(BuiltInRegistries.ENTITY_TYPE.getKey(entity.getType()).getPath()),
            entity instanceof EnderDragon ? 4.0 : 0.0,
            entity instanceof Witch,
            entity instanceof Ghast || entity instanceof Phantom || entity instanceof Vex || entity instanceof Blaze
                || entity instanceof Mob mob && mob.getNavigation() instanceof FlyingPathNavigation,
            entity instanceof EnderDragon,
            entity instanceof Shulker || entity instanceof EndCrystal);
    }

    /** The shield checks the damage type tag. GENERIC bypasses a shield, unlike
     * the ordinary arrow and melee sources used for the same armour estimate. */
    static DamageSource blockableSource(DamageSources kinds, Entity from, String way) {
        if (from == null || splashes(from)) return null;
        if ("blast".equals(way)) return kinds.explosion(from, from);
        if (from instanceof AbstractArrow arrow && arrow.getPierceLevel() > 0) return null;
        return switch (from) {
            case ThrownTrident trident -> kinds.trident(trident, trident.getOwner());
            case AbstractArrow arrow -> kinds.arrow(arrow, arrow.getOwner());
            case Fireball fireball -> kinds.fireball(fireball, fireball.getOwner());
            case WitherSkull skull -> kinds.witherSkull(skull, skull.getOwner());
            case Projectile shot -> kinds.thrown(shot, shot.getOwner());
            case LivingEntity mob -> kinds.mobAttack(mob);
            default -> null;
        };
    }

    /** A thrown potion: it breaks where it lands and splashes around, so a raised shield stops none of it. */
    static boolean splashes(Entity shot) {
        return shot instanceof AbstractThrownPotion;
    }

    /**
     * What one blow of a creature that walks up to strike takes from a player
     * before armour, at this difficulty: its kind's attack damage from the
     * game's default attributes (the same on every client), with the weapon
     * in its hand, scaled as the game scales a mob's blow (easy: half and one
     * more; hard: half again). A slime strikes by its size, a magma cube two
     * more. 0 for a creature that does not strike. Shown with its health
     * (500 for a warden), a fight was taken on that two blows end.
     */
    static double blow(Entity entity, Difficulty difficulty) {
        if (!(entity instanceof LivingEntity living) || !canStrike(entity)
            || !DefaultAttributes.hasSupplier(living.getType())) return 0.0;
        @SuppressWarnings("unchecked")
        AttributeSupplier supplier = DefaultAttributes.getSupplier((EntityType<? extends LivingEntity>) living.getType());
        if (!supplier.hasAttribute(Attributes.ATTACK_DAMAGE)) return 0.0;
        double base = supplier.getBaseValue(Attributes.ATTACK_DAMAGE);
        if (entity instanceof Slime slime) base = slime.getSize() + (entity instanceof MagmaCube ? 2.0 : 0.0);
        double hit = living.getMainHandItem().getOrDefault(DataComponents.ATTRIBUTE_MODIFIERS, ItemAttributeModifiers.EMPTY)
            .compute(Attributes.ATTACK_DAMAGE, base, EquipmentSlot.MAINHAND);
        return scaled(hit, difficulty);
    }

    /**
     * A creature's hurt to a player as the difficulty scales it
     * (DamageSource.scalesWithDifficulty, Player.hurtServer): easy half and
     * one more, at most the hurt itself; hard half again; peaceful none.
     */
    static double scaled(double hit, Difficulty difficulty) {
        return switch (difficulty) {
            case PEACEFUL -> 0.0;
            case EASY -> Math.min(hit / 2.0 + 1.0, hit);
            case HARD -> hit * 1.5;
            default -> hit;
        };
    }

    /**
     * Walks up to strike now. A mob with both attack modes can switch based
     * on its equipment, independently of its class's ranged capability.
     */
    static boolean walksUpToStrike(Entity entity) {
        return !of(entity).selfDestructs() && !keepsDistance(entity);
    }

    /**
     * Some shooters also deliver a blow without changing weapons.
     * BlazeAttackGoal.tick uses distanceToSqr < 4 with sight. Both attacks
     * share attackTime, set to 20 ticks after a blow. This is a 3-D distance
     * between positions, independent of flight, equipment and attack boxes.
     */
    static double contactRange(Entity entity) {
        return entity instanceof Blaze ? 2.0 : 0.0;
    }

    static boolean canStrike(Entity entity) {
        return contactRange(entity) > 0.0 || walksUpToStrike(entity);
    }

    /** Ranged weapons whose absence restores a melee goal. Only the class is
     * cached. The same attacker can lose or pick up its weapon after spawning. */
    private static Item rangedWeapon(Entity entity) {
        if (entity instanceof AbstractSkeleton) return Items.BOW;
        if (entity instanceof AbstractPiglin) return Items.CROSSBOW;
        if (entity instanceof Drowned) return Items.TRIDENT;
        return null;
    }

    /** Observed aggression or a player-specific trigger for a normally conditional attacker. */
    static boolean hostileToBody(Entity entity, Player player, boolean angeredByBody) {
        Kind kind = of(entity);
        if (kind.gazeAngers()) return angeredByBody;
        if (entity instanceof net.minecraft.world.entity.TamableAnimal pet && pet.isTame()) return false;
        if (entity instanceof Piglin && player != null && turningConditionHolds(entity, player)) return true;
        if (kind.waitsUntilAngry() && entity instanceof Mob mob) return mob.isAggressive();
        return entity instanceof Enemy;
    }

    /**
     * Blocks a second on level ground for legs pushing at 1: each tick they
     * push 0.98 of their input at the walker's speed, and the ground keeps
     * 0.6 x 0.91 of the motion into the next tick.
     */
    private static final double GROUND_PACE = 20.0 * 0.98 / (1.0 - 0.6 * 0.91);

    /** A sprint carries a player at 1.3 times its walk. */
    static final double SPRINT_FACTOR = 1.3;

    /**
     * How fast a creature that walks up to strike covers level ground, in
     * blocks a second, from its movement_speed as the client holds it (a baby
     * or a slowed creature included). A mob's legs take that speed as both
     * their input and their push, so its pace goes with the speed's square: a
     * zombie 2.3, a baby zombie 5.1, a spider 3.9. The pace its chase sets on
     * the server is not sent to clients; most chase at the speed itself, a
     * skeleton with a sword at 1.2 times it. 0 for a creature that does not
     * walk up to strike or does not walk on the ground.
     */
    static double landPace(Entity entity) {
        return walksUpToStrike(entity) && !of(entity).flies() && pace(entity) < Double.POSITIVE_INFINITY ? pace(entity) : 0.0;
    }

    /**
     * How fast any creature that moves by itself covers level ground, in
     * blocks a second, as landPace reckons it: a creeper 2.7, a skeleton 2.7.
     * A creature that flies is said at twenty times its movement_speed a
     * second, a pace its air drag never lets it reach; one with no
     * movement_speed or no path finder of its own at +infinity: either is the
     * soonest it can come, never later. 0 for one that never moves (a
     * shulker) and for what is no creature.
     */
    static double pace(Entity entity) {
        // The rider turns around its seat. Translation is the root vehicle's,
        // shared even by a ranged second passenger. A stationary boat gives
        // no measure of how soon it could arrive.
        Entity root = entity.getRootVehicle();
        if (!(root instanceof Mob mob)) {
            if (root == entity) return 0.0;
            double seen = horizontalSpeed(root);
            return seen > 0.0 ? seen : Double.POSITIVE_INFINITY;
        }
        if (of(root).fixed()) return 0.0;
        if (!mob.getAttributes().hasAttribute(Attributes.MOVEMENT_SPEED)) return Double.POSITIVE_INFINITY;
        double speed = mob.getAttributeValue(Attributes.MOVEMENT_SPEED);
        if (of(root).flies()) return speed * 20.0;
        if (!(mob.getNavigation() instanceof GroundPathNavigation) && !swimming(mob))
            return Double.POSITIVE_INFINITY;
        // SpearUseGoal and SpearAttack apply the root mob's charge modifier
        // to navigation speed. It enters both movement input and acceleration.
        double charge = root.getFirstPassenger() instanceof Mob first
                && first.getMainHandItem().has(DataComponents.KINETIC_WEAPON) ? mob.chargeSpeedModifier() : 1.0;
        return groundPace(speed, charge, root.isVehicle() ? horizontalSpeed(root) : 0.0);
    }

    static double groundPace(double speed, double charge, double measured) {
        double stride = speed * charge;
        return Math.max(measured, stride * stride * GROUND_PACE);
    }

    static double horizontalSpeed(Entity entity) {
        return Math.hypot(entity.getX() - entity.xo, entity.getZ() - entity.zo) * 20.0;
    }

    /** An amphibious creature can enter the water from a bank. A water-bound
     * one can change depth only while it is in water. */
    static boolean swimming(Entity source) {
        return source instanceof Mob mob && (mob.getNavigation() instanceof AmphibiousPathNavigation
            || mob.isInWater() && mob.getNavigation() instanceof WaterBoundPathNavigation);
    }

    /** Mob.DEFAULT_ATTACK_REACH: how far a creature's attack box grows past its own box, with nothing in its hand that says otherwise. */
    private static final double DEFAULT_ATTACK_REACH = Math.sqrt(2.04) - 0.6;

    /**
     * How far apart, centre to centre on level ground, a creature that walks
     * up to strike reaches the target with its blow (Mob.isWithinMeleeAttackRange):
     * its box (with what it rides) grows by its weapon's attack range
     * (DataComponents.ATTACK_RANGE, a spear's) or DEFAULT_ATTACK_REACH, and a
     * blow lands while that box meets the target's. Boxes meet corner to
     * corner farthest, so the reach is said there: root two times the half
     * widths and the growth. 0 for a creature that does not walk up to strike
     * and for one that strikes with its body instead (the dragon: bodyStrikes).
     */
    static double reach(Entity entity, Entity target) {
        if (contactRange(entity) > 0.0) return contactRange(entity);
        if (!(entity instanceof Mob mob) || !walksUpToStrike(entity) || of(entity).wingPush() > 0.0) return 0.0;
        AttackRange range = mob.getActiveItem().get(DataComponents.ATTACK_RANGE);
        double grow = range == null ? DEFAULT_ATTACK_REACH : range.effectiveMaxRange(mob);
        double half = mob.getBbWidth() / 2.0;
        if (mob.getVehicle() != null) half = Math.max(half, mob.getVehicle().getBbWidth() / 2.0);
        return Math.sqrt(2.0) * (half + grow + target.getBbWidth() / 2.0);
    }

    /**
     * Seconds between two blows of a creature that walks up to strike, at the
     * soonest: MeleeAttackGoal.getAttackInterval 20 ticks (zombies, spiders,
     * wither skeletons, endermen), PiglinAi and PiglinBruteAi
     * MELEE_ATTACK_COOLDOWN 20, WardenAi MELEE_ATTACK_COOLDOWN 18,
     * HoglinAi and Zoglin ATTACK_INTERVAL 40 (a baby's 15); a slime strikes
     * on every touch, held back only by the half second a struck player
     * cannot be hurt again (LivingEntity.invulnerableTime 20, hurt again past
     * 10). 0 for a creature that does not walk up to strike.
     */
    static double strikeIntervalS(Entity entity) {
        if (!canStrike(entity) || of(entity).wingPush() > 0.0) return 0.0;
        double ticks;
        if (entity instanceof Slime) ticks = HURT_AGAIN_TICKS;
        else if (entity instanceof Warden) ticks = 18;
        else if (entity instanceof Hoglin || entity instanceof Zoglin) ticks = ((LivingEntity) entity).isBaby() ? 15 : 40;
        else ticks = 20;
        return Math.max(ticks, HURT_AGAIN_TICKS) / 20.0;
    }

    /** Ticks after a hurt before a player can be hurt again by a blow no harder (LivingEntity.hurtServer: invulnerableTime 20, over 10). */
    static final double HURT_AGAIN_TICKS = 10;

    /**
     * What a creature that shoots does, from its shooting goal:
     * @param range how near its target must be for it to shoot, blocks
     * @param intervalS seconds from one shot (or volley) to the next at the soonest
     * @param needsSight it shoots only at what it sees
     * @param damage one shot's hurt to a player with no armour, at this
     *     difficulty; the blast of a ghast's fireball is not in it (power 1)
     * @param volley shots a volley, a fifth of a second and less apart
     */
    record Shots(double range, double intervalS, boolean needsSight, double damage, int volley, String rangedType) {
        double trackingRange() {
            return range + (rangedType.equals("fireball") || rangedType.equals("small_fireball") ? 8 : 0);
        }
    }

    static final double ARROW_SPEED = 1.6;
    static final int BOW_DRAW_TICKS = 20;

    static int bowIntervalTicks(boolean bogged, boolean hard) {
        int rest = bogged ? (hard ? 50 : 70) : (hard ? 20 : 40);
        return rest + BOW_DRAW_TICKS;
    }

    static double arrowDamage(Difficulty difficulty) {
        return scaled(Math.ceil(ARROW_SPEED * (2.0 + 0.11 * difficulty.getId())), difficulty);
    }

    /**
     * A creature's shooting, or null for one that does not shoot now (a
     * skeleton with no bow, a drowned with no trident):
     * - bow (skeleton and stray, plus bogged's own intervals): RangedBowAttackGoal
     *   waits attackIntervalMin after release, then takes another 20 ticks to draw.
     *   An arrow: AbstractArrow.setBaseDamageFromMob
     *   two and 0.11 a difficulty step on average, at 1.6 blocks a tick
     *   (AbstractSkeleton.performRangedAttack), hurt ceil(1.6 x base);
     * - crossbow (pillager, piglin): RangedCrossbowAttackGoal 8 blocks, a
     *   1.25 s charge and attackDelay 20 ticks and more; the same arrow;
     * - trident (drowned): DrownedTridentAttackGoal 10 blocks, 40 ticks, 8 hurt;
     * - witch: RangedAttackGoal 10 blocks, 60 ticks, a potion of harming 6;
     * - blaze: BlazeAttackGoal within its follow range (48), three fireballs 6
     *   ticks apart after a 60-tick charge and 100 ticks of rest, 5 hurt each;
     * - ghast: GhastShootFireballGoal 64 blocks, a 20-tick charge and 40 of
     *   rest, 6 hurt on the hit;
     * - guardian: GuardianAttackGoal within its follow range, its beam 80
     *   ticks (an elder's 60), its attack damage and 1 more (an elder's 2);
     * - shulker: ShulkerAttackGoal 20 blocks, 20 ticks and more, a bullet 4,
     *   which follows its target round corners;
     * - breeze: Shoot 16 blocks, about 29 ticks, a wind charge 1.
     */
    static Shots shoots(Entity entity, Difficulty difficulty) {
        if (!(entity instanceof LivingEntity living)) return null;
        double arrow = arrowDamage(difficulty);
        Item weapon = rangedWeapon(entity);
        if (weapon != null && !living.isHolding(weapon)) return null;
        if (weapon == Items.BOW) {
            boolean hard = difficulty == Difficulty.HARD;
            int ticks = bowIntervalTicks(entity instanceof Bogged, hard);
            return new Shots(15.0, ticks / 20.0, true, arrow, 1, "arrow");
        }
        if (weapon == Items.CROSSBOW || entity instanceof Pillager && living.isHolding(Items.CROSSBOW))
            return new Shots(8.0, 1.25 + 1.0, true, arrow, 1, "arrow");
        if (weapon == Items.TRIDENT) return new Shots(10.0, 2.0, true, scaled(8.0, difficulty), 1, "trident");
        if (entity instanceof Witch) return new Shots(10.0, 3.0, true, 6.0, 1, "splash_potion");
        if (entity instanceof Blaze) return new Shots(followRange(living), (60 + 100) / 20.0, true, scaled(5.0, difficulty), 3, "small_fireball");
        if (entity instanceof Ghast) return new Shots(64.0, 3.0, true, scaled(6.0, difficulty), 1, "fireball");
        if (entity instanceof Guardian) {
            boolean elder = entity instanceof ElderGuardian;
            double beam = baseAttack(living) + (elder ? 2.0 : 1.0);
            return new Shots(followRange(living), (elder ? 60 : 80) / 20.0, true, scaled(beam, difficulty), 1, "beam");
        }
        if (entity instanceof Shulker) return new Shots(20.0, 1.0, false, scaled(4.0, difficulty), 1, "shulker_bullet");
        if (entity instanceof Breeze) return new Shots(16.0, 29 / 20.0, true, scaled(1.0, difficulty), 1, "breeze_wind_charge");
        // Only while it swoops at what it targets (DragonStrafePlayerPhase): within 64 blocks at what it sees,
        // five ticks of charge; its fireball leaves a cloud of harming (DragonFireball: instant damage, 6).
        // Circling, landing, perched, taking off or charging, it shoots nothing.
        if (entity instanceof EnderDragon dragon
            && dragon.getPhaseManager().getCurrentPhase().getPhase() == EnderDragonPhase.STRAFE_PLAYER)
            return new Shots(64.0, 5 / 20.0, true, 6.0, 1, "dragon_fireball");
        return null;
    }

    /**
     * How far from its centre a creature's breath reaches while it sits on
     * its perch, 0 for none: the dragon's cloud, radius 5, centred 2.5 blocks
     * beyond its head, which is 6.5 blocks from its centre
     * (DragonSittingFlamingPhase, EnderDragon.aiStep): 6.5 + 2.5 + 5.
     */
    static double areaWithin(Entity entity) {
        return entity instanceof EnderDragon && sits(entity) ? 14.0 : 0.0;
    }

    private static double followRange(LivingEntity living) {
        return living.getAttributes().hasAttribute(Attributes.FOLLOW_RANGE) ? living.getAttributeValue(Attributes.FOLLOW_RANGE) : 16.0;
    }

    private static double baseAttack(LivingEntity living) {
        return living.getAttributes().hasAttribute(Attributes.ATTACK_DAMAGE) ? living.getAttributeBaseValue(Attributes.ATTACK_DAMAGE) : 0.0;
    }

    /**
     * What a creature that blows itself up does:
     * @param swellsWithin how near its target it comes before it swells
     *     (SwellGoal: 3 blocks)
     * @param stopsBeyond swelling, it stops once its target is farther (SwellGoal: 7)
     * @param fuseLeftS seconds to its blast: the whole fuse (Creeper maxSwell
     *     30 ticks) before it swells, what is left once it does
     * @param power its blast's power (Creeper explosionRadius 3, twice that
     *     charged); the blast's hurt is the explosion's, not the creature's
     * @param needsSight it swells only at a target it sees (SwellGoal), and
     *     stops when it no longer does
     */
    record Blast(double swellsWithin, double stopsBeyond, double fuseLeftS, double power, boolean needsSight) {
        /** How far the blast hurts at all: ServerExplosion's damage radius, twice its power. */
        double hurtsWithin() {
            return 2.0 * power;
        }
    }

    /** A creature's blast, or null for one that does not blow itself up. */
    static Blast blast(Entity entity) {
        if (!(entity instanceof Creeper creeper)) return null;
        double left = swelling(entity) ? fuseLeft(entity) : CREEPER_FUSE;
        return new Blast(swellsWithin(entity), 7.0, left / 20.0, creeper.isPowered() ? 6.0 : 3.0, true);
    }

    /**
     * How fast a player walks on level ground, in blocks a second: a player's
     * input is whole, so the pace goes with movement_speed itself (4.3 with no
     * effects). A sprint running now is taken off.
     */
    static double walkPace(Player player) {
        double speed = player.getAttributeValue(Attributes.MOVEMENT_SPEED);
        return (player.isSprinting() ? speed / SPRINT_FACTOR : speed) * GROUND_PACE;
    }

    /** A creature that keeps its distance and shoots: it is closed on, not waited for. */
    static boolean keepsDistance(Entity entity) {
        Item weapon = rangedWeapon(entity);
        return weapon == null ? of(entity).keepsDistance() : ((LivingEntity) entity).isHolding(weapon);
    }

    /** Swelling to blow up. Hissing near a player is the swell direction; isIgnited is only flint and steel. */
    static boolean swelling(Entity entity) {
        return entity instanceof Creeper creeper && (creeper.isIgnited() || creeper.getSwellDir() > 0);
    }

    /**
     * A dragon sitting on its perch: its wings push what stands in their
     * reach but do not strike, and it stays where it is. Risen (or landing),
     * they strike and throw.
     */
    static boolean sits(Entity entity) {
        return entity instanceof EnderDragon dragon && dragon.getPhaseManager().getCurrentPhase().isSitting();
    }

    /** The hover phase also reports sitting but does not deflect arrows. */
    static boolean arrowsGlance(Entity entity) {
        return entity instanceof EnderDragon dragon && dragon.getPhaseManager().getCurrentPhase() instanceof
            net.minecraft.world.entity.boss.enderdragon.phases.AbstractDragonSittingPhase;
    }

    /**
     * Its body strikes and throws whatever stands in its push reach right
     * now: a creature with wings off its perch (risen or landing), its parts
     * placed about it. Sitting, the wings push without striking.
     */
    static boolean bodyStrikes(Entity entity) {
        if (of(entity).wingPush() <= 0.0 || sits(entity)) return false;
        for (Entity part : parts(entity)) if (placed(part, entity)) return true;
        return false;
    }

    /** A part placed about its creature: with no AI the parts are never placed and stay at the world's origin. */
    static boolean placed(Entity part, Entity whole) {
        return part.distanceToSqr(whole) < 400.0;
    }

    /**
     * What a shot gains in pace a tick on its way, 0 for one that only slows:
     * a fireball or a skull, which costs more than an arrow (a burn, a blast,
     * a withering), speeds up as it flies.
     */
    /**
     * A shot on its way into a box: in how many seconds it first enters it,
     * where it is now, and the hit it carries (its shooter's, scaled to the
     * difficulty, before armour; NaN when the game gives the client no way to
     * know it).
     */
    record Flight(double inS, Vec3 from, double hurt, Vec3 intercept) {}

    /** Starting cloud radius or splash radius in blocks. Growth and relocation happen after impact. */
    static double impactRadius(Entity shot) {
        if (shot instanceof DragonFireball || shot instanceof ThrownLingeringPotion) return 3.0;
        if (shot instanceof ThrownSplashPotion) return 4.0;
        return 0.0;
    }

    /**
     * Whether a shot (an arrow, trident, fireball, skull, bullet, not a
     * fishing hook), keeping its course, enters the box within horizonS, as
     * the game moves it each tick: it moves by its speed, then an arrow slows
     * (0.99, 0.6 in water) and falls by its gravity. A fireball accelerates
     * before its move and tests its position against the age-expanded box.
     */
    static Flight flight(Entity shot, net.minecraft.world.phys.AABB box, double horizonS, Difficulty difficulty) {
        if (!(shot instanceof Projectile projectile)
            || shot instanceof net.minecraft.world.entity.projectile.FishingHook || !shot.isAlive()) return null;
        double gain = shotSpeedUp(shot);
        Vec3 w = shot.getDeltaMovement();
        if (gain <= 0.0 && w.lengthSqr() < 1e-4) return null;
        boolean water = shot.isInWater();
        boolean fireball = shot instanceof Fireball;
        double drag = fireball || gain > 0.0 ? (water ? 0.8 : 0.95)
            : shot instanceof ThrownTrident ? 0.99 : water ? 0.6 : 0.99;
        double gravity = shot.getGravity();
        AABB into = fireball ? null : box.inflate(shot.getBbWidth() / 2.0, shot.getBbHeight() / 2.0, shot.getBbWidth() / 2.0);
        Vec3 p = flightOrigin(shot);
        double speed = w.length();
        int ticks = (int) Math.ceil(horizonS * 20.0);
        for (int t = 0; t < ticks; t++) {
            if (fireball) {
                if (into == null || shot.tickCount + t < 8) into = projectileTarget(box, shot.tickCount + t + 1);
                w = w.add(w.normalize().scale(gain)).scale(drag);
            }
            Vec3 next = p.add(w);
            if (into.contains(p)) return new Flight(t / 20.0, shot.position(), hurtOf(projectile, speed, difficulty), p);
            java.util.Optional<Vec3> enters = into.clip(p, next);
            if (enters.isPresent()) {
                double along = enters.get().distanceTo(p) / Math.max(1e-9, w.length());
                return new Flight((t + along) / 20.0, shot.position(), hurtOf(projectile, speed, difficulty), enters.get());
            }
            p = next;
            if (fireball) continue;
            if (gain > 0.0) {
                if (w.lengthSqr() > 1e-8) w = w.add(w.normalize().scale(gain));
                w = w.scale(drag);
            } else {
                w = w.scale(drag).add(0.0, -gravity, 0.0);
            }
        }
        return null;
    }

    static Vec3 flightOrigin(Entity shot) {
        return shot instanceof Fireball ? shot.position() : shot.position().add(0, shot.getBbHeight() * .5, 0);
    }

    /** ProjectileUtil.computeMargin at the tick being tested, including future ticks. */
    static AABB projectileTarget(AABB box, double age) {
        return box.inflate(Math.clamp((Math.floor(age) - 2) / 20.0, 0.0, 0.3));
    }

    /** The hit a shot carries: its shooter's (shoots), else an arrow's ceil(speed x 2), else not known. */
    private static double hurtOf(Projectile shot, double speed, Difficulty difficulty) {
        Entity owner = shot.getOwner();
        Shots shots = owner == null ? null : shoots(owner, difficulty);
        if (shots != null) return shots.damage();
        if (shot instanceof AbstractArrow) return Math.ceil(speed * 2.0);
        return Double.NaN;
    }

    /**
     * How far a hit pushes a player standing on open ground, blocks, before
     * knockback resistance or a shield (not counted yet): what may throw the
     * Body off an edge. Each hurt from a creature or shot pushes by 0.4
     * (LivingEntity.knockback from hurt) and lifts it 0.4; a blow adds half
     * the creature's attack_knockback attribute and its weapon's Knockback
     * level (Mob.doHurtTarget, causeExtraKnockback); an arrow adds 0.6 for
     * each Punch level on its shooter's bow (AbstractArrow.doKnockback); a
     * blast pushes by 1 - distance / (2 x power) at its centre's side, all of
     * the Body taken as seen (Explosion). A hoglin or zoglin throws what it
     * strikes besides: up to 0.7 x its attack_knockback across and 0.5 x
     * up (HoglinBase.throwTarget, counted at the top of its random share). A
     * ravager's blow on a raised shield, or its roar, pushes 4 across and
     * 0.2 up (Ravager.strongKnockback). The push is then carried by the
     * game's own motion: 0.91 a tick in the air while gravity (0.08, 0.98)
     * brings it down, then the ground's 0.546 until it stops. Counted
     * generously: both pushes of a blow are added, not halved. A creature
     * with wings throws by its wings (wingThrow) at this distance from its
     * middle, or by its blow, whichever is farther.
     */
    static double knockback(Entity attacker, double distance) {
        Blast blast = blast(attacker);
        if (blast != null) {
            double radius = 2.0 * blast.power();
            if (distance >= radius) return 0.0;
            double push = 1.0 - distance / radius;
            return pushedBlocks(push, push);
        }
        double wings = of(attacker).wingPush();
        if (wings > 0.0) return Math.max(pushedBlocks(0.4, 0.4), wingThrow(wings, distance, pushReach(attacker)));
        return meleeKnockback(attacker, Integer.MAX_VALUE);
    }

    static double meleeKnockback(Entity attacker, int ticks) {
        double push = 0.4;
        double knock = attacker instanceof LivingEntity living && living.getAttributes().hasAttribute(Attributes.ATTACK_KNOCKBACK)
            ? living.getAttributeValue(Attributes.ATTACK_KNOCKBACK) : 0.0;
        if (attacker instanceof Hoglin || attacker instanceof Zoglin)
            return pushedBlocks(push + 0.7 * knock, 0.4 + 0.5 * knock, ticks);
        if (attacker instanceof net.minecraft.world.entity.monster.Ravager)
            return pushedBlocks(push + 4.0, 0.4 + 0.2, ticks);
        if (attacker instanceof LivingEntity living) {
            if (living.getAttributes().hasAttribute(Attributes.ATTACK_KNOCKBACK))
                push += 0.5 * living.getAttributeValue(Attributes.ATTACK_KNOCKBACK);
            push += 0.5 * enchantmentLevel(living.getMainHandItem(), net.minecraft.world.item.enchantment.Enchantments.KNOCKBACK);
            if (living.isHolding(Items.BOW) || living.isHolding(Items.CROSSBOW)) {
                net.minecraft.world.item.ItemStack bow = living.isHolding(Items.BOW)
                    ? (living.getMainHandItem().is(Items.BOW) ? living.getMainHandItem() : living.getOffhandItem())
                    : (living.getMainHandItem().is(Items.CROSSBOW) ? living.getMainHandItem() : living.getOffhandItem());
                push += 0.6 * enchantmentLevel(bow, net.minecraft.world.item.enchantment.Enchantments.PUNCH);
            }
        }
        return pushedBlocks(push, 0.4, ticks);
    }

    private static int enchantmentLevel(net.minecraft.world.item.ItemStack stack,
                                        net.minecraft.resources.ResourceKey<net.minecraft.world.item.enchantment.Enchantment> key) {
        int level = 0;
        for (var entry : stack.getEnchantments().entrySet()) if (entry.getKey().is(key)) level = Math.max(level, entry.getIntValue());
        return level;
    }

    /**
     * Blocks the wings of a creature throw a player standing this far from its
     * middle on level ground, the creature staying where it is: every tick
     * the player is within their reach and not risen over them (2 blocks) they
     * push it away by wingPush x d / max(d², 0.1) and lift it 0.2
     * (EnderDragon.knockBack), and the game's motion carries it as
     * pushedBlocks does. A creature that flies on with the player in its
     * reach, or an edge the throw goes over, carries it farther.
     */
    static double wingThrow(double wingPush, double distance, double reach) {
        double r = Math.max(0.0, distance), v = 0.0, y = 0.0, vy = 0.0;
        for (int tick = 0; tick < 400; tick++) {
            if (r < reach && y < 2.0) {
                v += wingPush * r / Math.max(r * r, 0.1);
                vy += 0.2;
            }
            if (y <= 0.0 && vy <= 0.0 && v < 0.003) break;
            r += v;
            y += vy;
            if (y <= 0.0) {
                y = 0.0;
                vy = 0.0;
                v *= 0.546;
            } else {
                v *= 0.91;
                vy = (vy - 0.08) * 0.98;
            }
        }
        return r - Math.max(0.0, distance);
    }

    /**
     * How far from its centre, sideways, a creature's push reaches a body
     * beside it, as the game takes it: a creature with wings pushes whatever
     * is in its parts' boxes grown by its wing push (EnderDragon.knockBack);
     * any other creature strikes from its own box grown by its attack reach.
     */
    static double pushReach(Entity entity) {
        if (contactRange(entity) > 0.0) return contactRange(entity);
        double wings = of(entity).wingPush();
        if (wings > 0.0) {
            double reach = 0.0;
            for (Entity part : parts(entity)) {
                if (!placed(part, entity)) continue;
                var box = part.getBoundingBox().inflate(wings);
                reach = Math.max(reach, Math.max(Math.max(Math.abs(box.minX - entity.getX()), Math.abs(box.maxX - entity.getX())),
                    Math.max(Math.abs(box.minZ - entity.getZ()), Math.abs(box.maxZ - entity.getZ()))));
            }
            return reach;
        }
        return entity.getBbWidth() / 2.0 + Math.sqrt(2.04);
    }

    /**
     * A hit box of a creature made of parts that hurts whatever living thing
     * it meets, every tick the game checks (EnderDragon.aiStep): the part's
     * box grown by across sideways, up above and down below, the hurt before
     * the difficulty, and whether it strikes on the perch too. The head and
     * the neck, grown by 1, strike for 10 in every phase; the wings, grown 4
     * across and moved 2 down (EnderDragon.knockBack), strike for 5 only off
     * the perch, and push in every phase.
     */
    record PartStrike(double across, double up, double down, double hurt, boolean onPerch) {
        AABB reach(AABB box) {
            return new AABB(box.minX - across, box.minY - down, box.minZ - across,
                box.maxX + across, box.maxY + up, box.maxZ + across);
        }
    }

    private static final java.util.Map<String, PartStrike> PART_STRIKES = java.util.Map.of(
        "head", new PartStrike(1.0, 1.0, 1.0, 10.0, true),
        "neck", new PartStrike(1.0, 1.0, 1.0, 10.0, true),
        "wing", new PartStrike(4.0, 0.0, 4.0, 5.0, false));

    /** Positions of the player's feet at which a wing pushes the body.
     * While perched this volume still pushes even though it deals no direct damage. */
    static AABB wingContact(AABB wing, double width, double height) {
        return PART_STRIKES.get("wing").reach(wing).inflate(width / 2, 0, width / 2).expandTowards(0, -height, 0);
    }

    /**
     * The most one strike of a creature's parts takes of a player whose box
     * is this, at this difficulty, before armour: the parts whose grown boxes
     * meet it now (PART_STRIKES). 0 when none does.
     */
    static double partStrikeOn(Entity creature, net.minecraft.world.phys.AABB body, Difficulty difficulty) {
        double most = 0.0;
        boolean sitting = sits(creature);
        for (Entity part : parts(creature)) {
            PartStrike strike = PART_STRIKES.get(partName(part));
            if (strike == null || !placed(part, creature) || (sitting && !strike.onPerch())) continue;
            var reach = strike.reach(part.getBoundingBox());
            if (reach.intersects(body)) most = Math.max(most, scaled(strike.hurt(), difficulty));
        }
        return most;
    }

    /** Blocks a push carries a player: through the air (0.91 a tick, gravity 0.08 and 0.98 down), then on the ground (0.546). */
    static double pushedBlocks(double across, double up) {
        return pushedBlocks(across, up, Integer.MAX_VALUE);
    }

    static double pushedBlocks(double across, double up, int ticks) {
        double moved = 0.0, y = 0.0, vy = up, v = across;
        for (int tick = 0; tick < 200 && ticks > 0 && (y > 0.0 || vy > 0.0); tick++, ticks--) {
            moved += v;
            y += vy;
            v *= 0.91;
            vy = (vy - 0.08) * 0.98;
        }
        for (int tick = 0; tick < 200 && ticks > 0 && v > 0.003; tick++, ticks--) {
            moved += v;
            v *= 0.546;
        }
        return moved;
    }

    /**
     * The Body's own blow on a creature with what it holds, as the game
     * deals it at a full swing (no critical hit, no Strength):
     * - the attack_damage of a bare hand (the player's base) plus the held
     *   item's main-hand modifiers (ItemAttributeModifiers, ADD_VALUE);
     * - enchantments, from the vanilla data (data/minecraft/enchantment):
     *   Sharpness 1 + 0.5 per level above the first; Smite, Bane of
     *   Arthropods and Impaling 2.5 a level on the creatures their tags name
     *   (the client cannot call EnchantmentHelper.modifyDamage);
     * - then the creature's armour and toughness (CombatRules).
     * The swing's wait is 20 / attack_speed ticks (base plus the item's
     * modifiers). The weapon wears by its Weapon component's damage per
     * attack, so it has floor(uses left / that) blows before it breaks; after
     * that the bare hand. A blow lands no oftener than a struck creature can
     * be hurt again, and on a creature made of parts whole only when its weak
     * part is within reach now. Blows to kill and seconds count the swings
     * only, each at its full wait, not the walk to the creature nor the time
     * out of its reach: the kill takes at the soonest that long.
     */
    record Blow(double hurt, double everyS, int blowsBeforeBreak, double bareHurt, double bareEveryS,
                int blowsToKill, int weaponBlows, double killS) {}

    static Blow bodyBlow(Player player, LivingEntity target) {
        return bodyBlow(player, target, player.getMainHandItem());
    }

    /** The same blow with this item in the main hand instead (the empty stack: the bare hand). */
    static Blow bodyBlow(Player player, LivingEntity target, net.minecraft.world.item.ItemStack held) {
        double baseHit = player.getAttributeBaseValue(Attributes.ATTACK_DAMAGE);
        double baseSpeed = player.getAttributeBaseValue(Attributes.ATTACK_SPEED);
        double[] add = {0.0, 0.0};
        held.getOrDefault(net.minecraft.core.component.DataComponents.ATTRIBUTE_MODIFIERS, ItemAttributeModifiers.EMPTY)
            .forEach(net.minecraft.world.entity.EquipmentSlot.MAINHAND, (attribute, modifier) -> {
                if (modifier.operation() != net.minecraft.world.entity.ai.attributes.AttributeModifier.Operation.ADD_VALUE) return;
                if (attribute.is(Attributes.ATTACK_DAMAGE)) add[0] += modifier.amount();
                if (attribute.is(Attributes.ATTACK_SPEED)) add[1] += modifier.amount();
            });
        double hit = baseHit + add[0] + enchantmentBonus(held, target);
        double hurt = onPartInReach(player, target, throughArmour(target, hit));
        double bareHurt = onPartInReach(player, target, throughArmour(target, baseHit));
        // A creature struck is hurt again only past HURT_AGAIN_TICKS (LivingEntity.hurtServer): a faster swing lands nothing more.
        double everyS = Math.max(1.0 / Math.max(0.01, baseSpeed + add[1]), HURT_AGAIN_TICKS / 20.0);
        double bareEveryS = Math.max(1.0 / Math.max(0.01, baseSpeed), HURT_AGAIN_TICKS / 20.0);
        net.minecraft.world.item.component.Weapon weapon = held.get(net.minecraft.core.component.DataComponents.WEAPON);
        int beforeBreak = Integer.MAX_VALUE;
        if (held.isDamageableItem() && weapon != null && weapon.itemDamagePerAttack() > 0)
            beforeBreak = Math.max(0, (held.getMaxDamage() - held.getDamageValue()) / weapon.itemDamagePerAttack());
        double health = target.getHealth() + target.getAbsorptionAmount();
        int weaponBlows = hurt > 0.0 ? (int) Math.min(beforeBreak, Math.ceil(health / hurt)) : 0;
        double left = health - weaponBlows * hurt;
        int bareBlows = left > 1e-9 ? (bareHurt > 0.0 ? (int) Math.ceil(left / bareHurt) : Integer.MAX_VALUE) : 0;
        int blows = bareBlows == Integer.MAX_VALUE ? Integer.MAX_VALUE : weaponBlows + bareBlows;
        double killS = blows == Integer.MAX_VALUE ? Double.POSITIVE_INFINITY : weaponBlows * everyS + bareBlows * bareEveryS;
        return new Blow(hurt, everyS, beforeBreak, bareHurt, bareEveryS, blows, weaponBlows, killS);
    }

    /**
     * A blow on a creature made of parts as it lands from where the Body is
     * now: whole on its weak part when that is within the Body's reach, else
     * on another part for a quarter and one more (EnderDragon.hurt).
     */
    private static double onPartInReach(Player player, LivingEntity target, double hurt) {
        Entity weak = weakPart(target);
        if (weak == null) return hurt;
        net.minecraft.world.phys.AABB box = weak.getBoundingBox();
        Vec3 eye = player.getEyePosition();
        double dx = Math.max(0.0, Math.max(box.minX - eye.x, eye.x - box.maxX));
        double dy = Math.max(0.0, Math.max(box.minY - eye.y, eye.y - box.maxY));
        double dz = Math.max(0.0, Math.max(box.minZ - eye.z, eye.z - box.maxZ));
        double range = player.entityInteractionRange();
        return dx * dx + dy * dy + dz * dz <= range * range ? hurt : hurt / 4.0 + Math.min(hurt, 1.0);
    }

    /** Main-hand ADD_VALUE attack_damage bonus on this stack (0.0 when none). */
    static double attackDamageBonus(net.minecraft.world.item.ItemStack stack) {
        if (stack.isEmpty()) return 0.0;
        double[] add = {0.0};
        stack.getOrDefault(net.minecraft.core.component.DataComponents.ATTRIBUTE_MODIFIERS, ItemAttributeModifiers.EMPTY)
            .forEach(net.minecraft.world.entity.EquipmentSlot.MAINHAND, (attribute, modifier) -> {
                if (attribute.is(Attributes.ATTACK_DAMAGE)
                    && modifier.operation() == net.minecraft.world.entity.ai.attributes.AttributeModifier.Operation.ADD_VALUE)
                    add[0] += modifier.amount();
            });
        return add[0];
    }

    /** An item that adds to a player's blow in the main hand (ItemAttributeModifiers: attack_damage added). */
    static boolean addsToBlow(net.minecraft.world.item.ItemStack stack) {
        return attackDamageBonus(stack) > 0.0;
    }

    private static double enchantmentBonus(net.minecraft.world.item.ItemStack held, LivingEntity target) {
        double bonus = 0.0;
        int sharpness = enchantmentLevel(held, net.minecraft.world.item.enchantment.Enchantments.SHARPNESS);
        if (sharpness > 0) bonus += 1.0 + 0.5 * (sharpness - 1);
        var type = target.getType().builtInRegistryHolder();
        if (type.is(net.minecraft.tags.EntityTypeTags.SENSITIVE_TO_SMITE))
            bonus += 2.5 * enchantmentLevel(held, net.minecraft.world.item.enchantment.Enchantments.SMITE);
        if (type.is(net.minecraft.tags.EntityTypeTags.SENSITIVE_TO_BANE_OF_ARTHROPODS))
            bonus += 2.5 * enchantmentLevel(held, net.minecraft.world.item.enchantment.Enchantments.BANE_OF_ARTHROPODS);
        if (type.is(net.minecraft.tags.EntityTypeTags.SENSITIVE_TO_IMPALING))
            bonus += 2.5 * enchantmentLevel(held, net.minecraft.world.item.enchantment.Enchantments.IMPALING);
        return bonus;
    }

    private static double throughArmour(LivingEntity target, double hit) {
        double toughness = target.getAttributes().hasAttribute(Attributes.ARMOR_TOUGHNESS)
            ? target.getAttributeValue(Attributes.ARMOR_TOUGHNESS) : 0.0;
        return net.minecraft.world.damagesource.CombatRules.getDamageAfterAbsorb(target, (float) hit,
            target.damageSources().generic(), (float) target.getArmorValue(), (float) toughness);
    }

    // A polar bear turns on a player this near while its cub is within BEAR_CUB_NEAR
    // (PolarBear's protect-cub goal); the condition and its words read the same figures.
    private static final double BEAR_NEAR = 4.0;
    private static final double BEAR_CUB_NEAR = 8.0;

    /** Whether a stated neutral-mob trigger is true for the Body right now. */
    static boolean turningConditionHolds(Entity entity, Player player) {
        if (entity instanceof Piglin piglin) {
            return !piglin.isBaby() && !net.minecraft.world.entity.monster.piglin.PiglinAi.isWearingSafeArmor(player)
                && piglin.distanceToSqr(player) <= 16.0 * 16.0 && piglin.hasLineOfSight(player);
        }
        if (entity instanceof EnderMan enderman) return enderman.isCreepy() || enderman.hasBeenStaredAt();
        if (entity instanceof net.minecraft.world.entity.animal.polarbear.PolarBear bear) {
            return bear.distanceToSqr(player) <= BEAR_NEAR * BEAR_NEAR && (bear.isAggressive() || bear.level().getEntitiesOfClass(
                net.minecraft.world.entity.animal.polarbear.PolarBear.class, bear.getBoundingBox().inflate(BEAR_CUB_NEAR),
                cub -> cub.isBaby() && cub.isAlive()).size() > 0);
        }
        return entity instanceof Mob mob && mob.isAggressive();
    }

    /**
     * What turns a calm creature on the player, as the game decides it; null
     * for one that never does, or is the Body's or another's pet. Said as the
     * condition, so a creature that can hurt the Body once it happens is a
     * source with that condition:
     * - a piglin attacks a player in sight who wears no piglin-safe armour
     *   (PiglinAi.isWearingSafeArmor), and one who does when struck, or when
     *   a chest is opened or gold broken near it;
     * - an enderman when looked at in the head or struck;
     * - a zombified piglin, wolf, iron golem, bee or polar bear when struck
     *   (NeutralMob), the zombified piglins and wolves as a group; a bee also
     *   for its nest, a polar bear for its cub, a golem for a villager.
     */
    static String turnsOnWhen(Entity entity, Player player) {
        if (!(entity instanceof Mob mob) || !mob.isAlive()) return null;
        if (entity instanceof net.minecraft.world.entity.TamableAnimal pet && pet.isTame()) return null;
        if (entity instanceof Piglin piglin) {
            if (piglin.isBaby()) return null;
            return net.minecraft.world.entity.monster.piglin.PiglinAi.isWearingSafeArmor(player)
                ? "the Body strikes it or a piglin near it, opens a chest or breaks gold near it"
                : "it sees the Body: the Body wears no gold armour";
        }
        if (entity instanceof EnderMan) return "the Body looks at its head, or strikes it";
        if (entity instanceof net.minecraft.world.entity.monster.zombie.ZombifiedPiglin) return "the Body strikes it or one of its group";
        if (!(entity instanceof net.minecraft.world.entity.NeutralMob)) return null;
        if (entity instanceof net.minecraft.world.entity.animal.wolf.Wolf) return "the Body strikes it or a wolf of its pack";
        if (entity instanceof net.minecraft.world.entity.animal.bee.Bee) return "the Body strikes it or breaks its nest";
        if (entity instanceof net.minecraft.world.entity.animal.polarbear.PolarBear) return String.format(java.util.Locale.ROOT,
            "the Body strikes it or comes within %.0f blocks while its cub is within %.0f blocks", BEAR_NEAR, BEAR_CUB_NEAR);
        if (entity instanceof net.minecraft.world.entity.animal.golem.IronGolem) return "the Body strikes it or a villager near it";
        return "the Body strikes it";
    }

    static double shotSpeedUp(Entity shot) {
        return shot instanceof AbstractHurtingProjectile hurting ? hurting.accelerationPower : 0.0;
    }

    /**
     * How near a creature that blows itself up comes before it starts to
     * swell: a creeper starts within 3 blocks of its target (the game's
     * SwellGoal), and once swelling goes on until its target is 7 off. 0 for
     * one that does not.
     */
    static double swellsWithin(Entity entity) {
        return of(entity).selfDestructs() ? 3.0 : 0.0;
    }

    /** Ticks a swelling creeper has before it blows, read from how far its swell has gone (30 ticks from none). */
    static double fuseLeft(Entity entity) {
        if (!(entity instanceof Creeper creeper)) return Double.MAX_VALUE;
        return Math.max(0.0, (1.0 - creeper.getSwelling(1.0f)) * (CREEPER_FUSE - 2) + 2.0);
    }

    private static final int CREEPER_FUSE = 30;

    /** Shows it is about to shoot: a blaze is lit while it charges its fireballs. */
    static boolean charging(Entity entity) {
        return entity instanceof Blaze blaze && blaze.isOnFire() || entity instanceof Ghast ghast && ghast.isCharging();
    }

    /**
     * Whether this creature shows a client-synced charge state while preparing
     * or loosing its volley (a blaze is lit through charge and volley, unlit on
     * cooldown; a skeleton's bow draw is not reliably synced).
     */
    static boolean hasChargeSignal(Entity entity) {
        return entity instanceof Blaze || entity instanceof Ghast;
    }

    /** Shows its anger: an enderman screams. */
    static boolean screams(Entity entity) {
        return entity instanceof EnderMan enderman && enderman.isCreepy();
    }

    /** The server took a player's look as meeting its eyes. */
    static boolean staredAt(Entity entity) {
        return entity instanceof EnderMan enderman && enderman.hasBeenStaredAt();
    }

    /** The hit boxes a creature is made of besides its own: it is hit and hits with them. */
    static List<? extends Entity> parts(Entity entity) {
        return entity instanceof EnderDragon dragon ? Arrays.asList(dragon.getSubEntities()) : List.of();
    }

    /** One of the hit boxes of a creature made of parts: listed with the creature, not by itself. */
    static boolean isPart(Entity entity) {
        return entity instanceof EnderDragonPart;
    }

    /** The creature a part belongs to, or null for an entity that is no part. */
    static LivingEntity parentOf(Entity entity) {
        return entity instanceof EnderDragonPart part ? part.parentMob : null;
    }

    /** A part's name (head, neck, body, tail, wing), or null. */
    static String partName(Entity entity) {
        return entity instanceof EnderDragonPart part ? part.name : null;
    }

    /**
     * The part a blow or an arrow does its whole damage on, or null: the
     * dragon's head (any other part takes a quarter of it and one more).
     */
    static Entity weakPart(Entity entity) {
        return entity instanceof EnderDragon dragon ? dragon.head : null;
    }

    // Same part-placement check as the melee executor. A dragon without AI can have
    // uninitialised parts far outside its body until the first placement tick.
    private static final double HEAD_OFFSET_SQUARED = 400.0;

    static boolean headPlaced(EnderDragon dragon) {
        return dragon.head.distanceToSqr(dragon) < HEAD_OFFSET_SQUARED;
    }

    static boolean facingBody(Entity entity, Vec3 toBody) {
        return facing(front(entity), toBody, entity instanceof Ghast || entity instanceof Blaze);
    }

    static boolean facing(Vec3 front, Vec3 toBody, boolean yawOnly) {
        if (yawOnly) {
            front = new Vec3(front.x, 0, front.z);
            toBody = new Vec3(toBody.x, 0, toBody.z);
            if (toBody.lengthSqr() < 1e-6) return true;
        }
        return front.normalize().dot(toBody.normalize()) > 0.866;
    }

    /** Where a creature faces: the dragon faces where its head is. */
    static Vec3 front(Entity entity) {
        if (entity instanceof EnderDragon dragon && headPlaced(dragon)) {
            Vec3 toHead = dragon.head.position().subtract(dragon.position());
            if (toHead.lengthSqr() > 1e-6) return toHead.normalize();
        }
        return entity.getViewVector(1.0F);
    }

    /** The phase a creature with phases is in, as the game names it, or null. */
    static String phase(Entity entity) {
        if (!(entity instanceof EnderDragon dragon)) return null;
        return EnderDragonPhase.getById(dragon.getEntityData().get(EnderDragon.DATA_PHASE)).toString();
    }

    /**
     * What the creature's synched state shows, added to its entity fact:
     * swelling, the phase it is in (phase_id, phase) and where its head is
     * (head_pos).
     */
    static void observe(Entity entity, JsonObject observed) {
        if (of(entity).selfDestructs()) observed.addProperty("swelling", swelling(entity));
        if (entity instanceof EnderDragon dragon) {
            int phaseId = dragon.getEntityData().get(EnderDragon.DATA_PHASE);
            observed.addProperty("phase_id", phaseId);
            observed.addProperty("phase", EnderDragonPhase.getById(phaseId).toString());
            // The game's rules between it and a blow or a shot (EnderDragon.hurt and its sitting phases'
            // onHurt): a part other than the head takes a quarter of a blow, plus up to one; a projectile
            // does it no harm while it sits; end crystals standing heal it.
            JsonObject weak = new JsonObject();
            weak.addProperty("part", "head");
            weak.addProperty("others_take", 0.25);
            observed.add("weak_part", weak);
            observed.addProperty("projectiles_glance", arrowsGlance(dragon));
            observed.addProperty("crystals_heal", true);
            if (!headPlaced(dragon)) return;
            JsonArray headPos = new JsonArray();
            headPos.add(dragon.head.getX());
            headPos.add(dragon.head.getY());
            headPos.add(dragon.head.getZ());
            observed.add("head_pos", headPos);
        }
    }
}
