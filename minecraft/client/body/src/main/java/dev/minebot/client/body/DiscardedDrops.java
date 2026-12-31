package dev.minebot.client.body;

import baritone.utils.pathing.Avoidance;
import net.minecraft.client.multiplayer.ClientLevel;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/** Correlate inventory throws with the server's new item entities on the client thread. */
final class DiscardedDrops {
    // A throw's entity and stack metadata travel in separate packets. Keep the
    // expectation only through the vanilla pickup delay for a player throw.
    private static final int THROW_PICKUP_DELAY_TICKS = 40;
    private static final int ITEM_DESPAWN_TICKS = 6000;

    private record Throw(ClientLevel level, Vec3 origin, ItemStack stack, long expires) {}

    private final List<Throw> pending = new ArrayList<>();
    private final Map<UUID, List<Throw>> spawned = new HashMap<>();
    private final Map<UUID, Long> discarded = new HashMap<>();

    void expect(ClientLevel level, Vec3 origin, ItemStack stack, long tick) {
        pending.add(new Throw(level, origin, stack, tick + THROW_PICKUP_DELAY_TICKS));
    }

    void spawned(ItemEntity drop) {
        // The launch point is the player's eye minus 0.3. Allow one item
        // hitbox width for client/server position differences at the throw.
        List<Throw> possible = pending.stream().filter(attempt -> attempt.level() == drop.level()
            && drop.position().distanceToSqr(attempt.origin()) <= drop.getBbWidth() * drop.getBbWidth()).toList();
        if (!possible.isEmpty()) spawned.put(drop.getUUID(), possible);
    }

    void updated(ItemEntity drop, long tick) {
        ItemStack stack = drop.getItem();
        if (stack.isEmpty()) return;
        List<Throw> possible = spawned.remove(drop.getUUID());
        if (possible == null) return;
        for (Throw attempt : possible) {
            if (stack.getCount() == attempt.stack().getCount()
                && ItemStack.isSameItemSameComponents(stack, attempt.stack()) && pending.remove(attempt)) {
                discarded.put(drop.getUUID(), tick + ITEM_DESPAWN_TICKS);
                return;
            }
        }
    }

    boolean contains(ItemEntity drop) {
        return discarded.containsKey(drop.getUUID());
    }

    // Publish only immutable geometry. A Baritone search never follows live entities.
    private volatile List<AABB> drops = List.of();

    Avoidance.CellCost walkingCost(Avoidance.CellCost hazard) {
        return walkingCost(drops, hazard);
    }

    static Avoidance.CellCost walkingCost(List<AABB> boxes, Avoidance.CellCost hazard) {
        if (boxes.isEmpty()) return hazard;
        return (x, y, z, leaveTicks) -> {
            double cost = hazard == null ? 0 : hazard.extraTicks(x, y, z, leaveTicks);
            // Standing player at the cell centre, inflated by vanilla pickup reach (1, .5, 1).
            for (AABB box : boxes) {
                if (box.intersects(x - .8, y - .5, z - .8, x + 1.8, y + 2.3, z + 1.8)) {
                    return cost + 6; // A little over one walking step, once even for a pile.
                }
            }
            return cost;
        };
    }

    void tick(ClientLevel level, long tick) {
        pending.removeIf(attempt -> attempt.level() != level || attempt.expires() <= tick);
        spawned.values().removeIf(possible -> possible.stream().noneMatch(pending::contains));
        discarded.values().removeIf(expiry -> expiry <= tick);
        drops = discarded.isEmpty() ? List.of() : discarded.keySet().stream()
            .map(level::getEntity).filter(e -> e instanceof ItemEntity && e.isAlive())
            .map(e -> e.getBoundingBox()).toList();
    }

    void clear() {
        pending.clear();
        spawned.clear();
        discarded.clear();
        drops = List.of();
    }
}
