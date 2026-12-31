package dev.minebot.client.body;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * Pure planners for bounded menu recovery (cursor/grid stowing) and hotbar
 * melee weapon fallback selection. No game mutations occur here.
 */
final class MenuRecoveryPlan {
    static final int MAX_RECOVERY_CLICKS = 37;

    private MenuRecoveryPlan() {}

    record SlotView(
        int storageSlot,
        int menuSlot,
        String itemId,
        String stackKey,
        int count,
        int maxStack,
        boolean empty,
        boolean mayPlace
    ) {}

    record Step(int storageSlot, int menuSlot, int count, boolean merge) {}

    record HotbarCandidate(int slot, String itemPath, double attackDamageBonus, int weaponRank) {}

    /**
     * Plan an all-or-nothing stow of {@code carried} into {@code storageSlots}.
     * Compatible partial stacks (exact item id + component patch key) are filled
     * before empty slots. Returns an empty list if total available capacity is
     * strictly less than {@code carried.count()} so callers perform zero clicks.
     */
    static List<Step> planStow(SlotView carried, List<SlotView> storageSlots) {
        if (carried == null || carried.empty() || carried.count() <= 0) {
            return List.of();
        }
        String wantedItem = carried.itemId() == null ? "" : carried.itemId();
        String wantedKey = carried.stackKey() == null ? "{}" : carried.stackKey();
        int remaining = carried.count();
        List<Step> steps = new ArrayList<>();

        // Pass 1: top up compatible partial stacks.
        for (SlotView slot : storageSlots) {
            if (remaining <= 0) break;
            if (!slot.mayPlace() || slot.empty() || slot.menuSlot() < 0) continue;
            String slotKey = slot.stackKey() == null ? "{}" : slot.stackKey();
            if (!wantedItem.equals(slot.itemId()) || !wantedKey.equals(slotKey)) continue;
            int limit = Math.min(Math.max(1, carried.maxStack()), Math.max(1, slot.maxStack()));
            int room = limit - slot.count();
            if (room <= 0) continue;
            int move = Math.min(remaining, room);
            steps.add(new Step(slot.storageSlot(), slot.menuSlot(), move, true));
            remaining -= move;
        }

        // Pass 2: fill empty slots.
        for (SlotView slot : storageSlots) {
            if (remaining <= 0) break;
            if (!slot.mayPlace() || !slot.empty() || slot.menuSlot() < 0) continue;
            int limit = Math.min(Math.max(1, carried.maxStack()), Math.max(1, slot.maxStack()));
            int move = Math.min(remaining, limit);
            if (move <= 0) continue;
            steps.add(new Step(slot.storageSlot(), slot.menuSlot(), move, false));
            remaining -= move;
        }

        return remaining == 0 ? steps : List.of();
    }

    /**
     * Left-clicking a cursor stack transfers the exact planned count only when
     * it empties the cursor into a compatible slot with room, or when a merge
     * fills a partial stack right up to its vanilla stack limit. Otherwise
     * right-clicking one item per click is required to honor {@code max_stack}.
     */
    static boolean usesLeftClickForCursorStep(int remainingCursor, Step step, int slotCount, int vanillaMax) {
        if (step == null || step.count() <= 0) return false;
        int limit = Math.max(1, vanillaMax);
        if (remainingCursor == step.count() && slotCount + step.count() <= limit) return true;
        return step.merge() && slotCount + step.count() == limit;
    }

    static int cursorStepClicks(int remainingCursor, Step step, int slotCount, int vanillaMax) {
        if (step == null || step.count() <= 0) return 0;
        return usesLeftClickForCursorStep(remainingCursor, step, slotCount, vanillaMax) ? 1 : step.count();
    }

    static int estimateCursorStowClicks(
        int carriedCount,
        List<Step> steps,
        Map<Integer, SlotView> vanillaByMenuSlot,
        int carriedVanillaMax
    ) {
        int remaining = carriedCount;
        int clicks = 0;
        for (Step step : steps) {
            SlotView slot = vanillaByMenuSlot.get(step.menuSlot());
            int slotCount = slot == null ? 0 : slot.count();
            int vanillaMax = slot == null
                ? Math.max(1, carriedVanillaMax)
                : Math.min(Math.max(1, carriedVanillaMax), Math.max(1, slot.maxStack()));
            clicks += cursorStepClicks(remaining, step, slotCount, vanillaMax);
            remaining -= step.count();
        }
        return clicks;
    }

    /** Exact clicks executed by {@code moveCount}: pickup + destination drop(s) (+ return pickup if partial). */
    static int moveCountClicks(int sourceCount, int amount) {
        if (amount <= 0) return 0;
        return amount >= sourceCount ? 2 : amount + 2;
    }

    /**
     * Pick the hotbar slot holding the highest positive main-hand attack damage
     * bonus, breaking ties by lower {@code weaponRank} (better ranked melee
     * weapon) and then lower slot index. Returns -1 when no hotbar slot has a
     * positive bonus or when {@code currentSelectedSlot} already holds the best.
     */
    static int bestHotbarMeleeSlot(List<HotbarCandidate> hotbar, int currentSelectedSlot) {
        HotbarCandidate best = null;
        for (HotbarCandidate candidate : hotbar) {
            if (candidate == null || candidate.attackDamageBonus() <= 0.0) continue;
            if (best == null
                || candidate.attackDamageBonus() > best.attackDamageBonus() + 1e-9
                || (Math.abs(candidate.attackDamageBonus() - best.attackDamageBonus()) <= 1e-9
                    && (candidate.weaponRank() < best.weaponRank()
                        || (candidate.weaponRank() == best.weaponRank() && candidate.slot() < best.slot())))) {
                best = candidate;
            }
        }
        if (best == null || best.slot() == currentSelectedSlot) {
            return -1;
        }
        return best.slot();
    }
}
