package dev.minebot.client.body;

import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class MenuRecoveryPlanTest {
    @Test
    void mergesCompatiblePartialStackBeforeUsingEmptySlot() {
        var carried = new MenuRecoveryPlan.SlotView(-1, -1, "minecraft:apple", "{}", 6, 64, false, true);
        var slots = List.of(
            new MenuRecoveryPlan.SlotView(0, 36, "minecraft:apple", "{}", 60, 64, false, true),
            new MenuRecoveryPlan.SlotView(1, 37, "", "{}", 0, 64, true, true)
        );

        var steps = MenuRecoveryPlan.planStow(carried, slots);

        assertEquals(2, steps.size());
        assertEquals(new MenuRecoveryPlan.Step(0, 36, 4, true), steps.get(0));
        assertEquals(new MenuRecoveryPlan.Step(1, 37, 2, false), steps.get(1));
        assertEquals(6, steps.stream().mapToInt(MenuRecoveryPlan.Step::count).sum());
    }

    @Test
    void rejectsComponentMismatchAndReturnsEmptyAllOrNothingOnFullBag() {
        var carried = new MenuRecoveryPlan.SlotView(-1, -1, "minecraft:apple", "{custom=1}", 2, 64, false, true);
        var slots = List.of(
            new MenuRecoveryPlan.SlotView(0, 36, "minecraft:apple", "{}", 60, 64, false, true),
            new MenuRecoveryPlan.SlotView(1, 37, "minecraft:apple", "{custom=1}", 63, 64, false, true)
        );

        // Only 1 compatible slot left for count=2: must return empty (0 clicks, no partial mutation).
        var steps = MenuRecoveryPlan.planStow(carried, slots);
        assertTrue(steps.isEmpty());
    }

    @Test
    void respectsMayPlaceAndMaxStack() {
        var carried = new MenuRecoveryPlan.SlotView(-1, -1, "minecraft:oak_planks", "{}", 4, 64, false, true);
        var slots = List.of(
            new MenuRecoveryPlan.SlotView(0, 36, "", "{}", 0, 64, true, false),
            new MenuRecoveryPlan.SlotView(1, 37, "minecraft:oak_planks", "{}", 63, 64, false, true),
            new MenuRecoveryPlan.SlotView(2, 38, "", "{}", 0, 64, true, true)
        );

        var steps = MenuRecoveryPlan.planStow(carried, slots);
        assertEquals(List.of(
            new MenuRecoveryPlan.Step(1, 37, 1, true),
            new MenuRecoveryPlan.Step(2, 38, 3, false)
        ), steps);
    }

    @Test
    void honorsCallerSuppliedStorageOrderToAvoidTargetSlot() {
        var carried = new MenuRecoveryPlan.SlotView(-1, -1, "minecraft:apple", "{}", 1, 64, false, true);
        // Caller puts slot 2 before avoided output slot 1.
        var slots = List.of(
            new MenuRecoveryPlan.SlotView(2, 38, "", "{}", 0, 64, true, true),
            new MenuRecoveryPlan.SlotView(1, 37, "", "{}", 0, 64, true, true)
        );

        var steps = MenuRecoveryPlan.planStow(carried, slots);
        assertEquals(List.of(new MenuRecoveryPlan.Step(2, 38, 1, false)), steps);
    }

    @Test
    void ranksHotbarMeleeWeaponsByDamageBonusThenWeaponRank() {
        var hotbar = List.of(
            new MenuRecoveryPlan.HotbarCandidate(0, "dirt", 0.0, Integer.MAX_VALUE),
            new MenuRecoveryPlan.HotbarCandidate(1, "stone_pickaxe", 2.0, Integer.MAX_VALUE),
            new MenuRecoveryPlan.HotbarCandidate(2, "stone_axe", 8.0, 10),
            new MenuRecoveryPlan.HotbarCandidate(3, "wooden_sword", 3.0, 6)
        );

        assertEquals(2, MenuRecoveryPlan.bestHotbarMeleeSlot(hotbar, 0));
        // Already holding the best candidate -> -1 (no switch needed).
        assertEquals(-1, MenuRecoveryPlan.bestHotbarMeleeSlot(hotbar, 2));

        var tie = List.of(
            new MenuRecoveryPlan.HotbarCandidate(0, "iron_pickaxe", 4.0, Integer.MAX_VALUE),
            new MenuRecoveryPlan.HotbarCandidate(1, "stone_sword", 4.0, 4)
        );
        assertEquals(1, MenuRecoveryPlan.bestHotbarMeleeSlot(tie, 0));

        var none = List.of(
            new MenuRecoveryPlan.HotbarCandidate(0, "dirt", 0.0, Integer.MAX_VALUE)
        );
        assertEquals(-1, MenuRecoveryPlan.bestHotbarMeleeSlot(none, 0));
    }

    @Test
    void excludesReservedSlotCompletelyEvenWhenItIsTheOnlySlotWithRoom() {
        var carried = new MenuRecoveryPlan.SlotView(-1, -1, "minecraft:apple", "{}", 1, 64, false, true);
        // Only slot 3 (excluded by caller) is present in non-excluded list -> list is empty.
        var steps = MenuRecoveryPlan.planStow(carried, List.of());
        assertTrue(steps.isEmpty());
    }

    @Test
    void estimatesExactClicksForMaxStackRightClickSplitsAndBudgetOverflow() {
        var slot3 = new MenuRecoveryPlan.SlotView(3, 39, "", "{}", 0, 64, true, true);
        var slot4 = new MenuRecoveryPlan.SlotView(4, 40, "", "{}", 0, 64, true, true);
        var steps = List.of(
            new MenuRecoveryPlan.Step(3, 39, 2, false),
            new MenuRecoveryPlan.Step(4, 40, 2, false)
        );
        var byMenu = java.util.Map.of(39, slot3, 40, slot4);

        // First step puts 2 of 4 into empty slot (2 right-clicks); second puts remaining 2 of 2 (1 left-click).
        assertEquals(false, MenuRecoveryPlan.usesLeftClickForCursorStep(4, steps.get(0), 0, 64));
        assertEquals(2, MenuRecoveryPlan.cursorStepClicks(4, steps.get(0), 0, 64));
        assertEquals(true, MenuRecoveryPlan.usesLeftClickForCursorStep(2, steps.get(1), 0, 64));
        assertEquals(1, MenuRecoveryPlan.cursorStepClicks(2, steps.get(1), 0, 64));
        assertEquals(3, MenuRecoveryPlan.estimateCursorStowClicks(4, steps, byMenu, 64));

        // Merge that fills partial stack to vanilla max uses 1 left-click; partial merge under cap uses right-clicks.
        var partialStep = new MenuRecoveryPlan.Step(3, 39, 4, true);
        assertEquals(true, MenuRecoveryPlan.usesLeftClickForCursorStep(10, partialStep, 60, 64));
        assertEquals(1, MenuRecoveryPlan.cursorStepClicks(10, partialStep, 60, 64));
        assertEquals(false, MenuRecoveryPlan.usesLeftClickForCursorStep(10, partialStep, 50, 64));
        assertEquals(4, MenuRecoveryPlan.cursorStepClicks(10, partialStep, 50, 64));

        // Splitting 38 items into 38 slots of 1 takes 37 right-clicks + 1 left-click = 38 > MAX_RECOVERY_CLICKS (37).
        var manySteps = new java.util.ArrayList<MenuRecoveryPlan.Step>();
        var manyMap = new java.util.HashMap<Integer, MenuRecoveryPlan.SlotView>();
        for (int i = 0; i < 38; i++) {
            manySteps.add(new MenuRecoveryPlan.Step(i, 9 + i, 1, false));
            manyMap.put(9 + i, new MenuRecoveryPlan.SlotView(i, 9 + i, "", "{}", 0, 64, true, true));
        }
        assertEquals(38, MenuRecoveryPlan.estimateCursorStowClicks(38, manySteps, manyMap, 64));
        assertTrue(MenuRecoveryPlan.estimateCursorStowClicks(38, manySteps, manyMap, 64) > MenuRecoveryPlan.MAX_RECOVERY_CLICKS);
        var withinBudget = new java.util.ArrayList<MenuRecoveryPlan.Step>();
        for (int i = 0; i < 37; i++) {
            withinBudget.add(new MenuRecoveryPlan.Step(i, 9 + i, 1, false));
        }
        assertEquals(37, MenuRecoveryPlan.estimateCursorStowClicks(37, withinBudget, manyMap, 64));
        assertTrue(MenuRecoveryPlan.estimateCursorStowClicks(37, withinBudget, manyMap, 64) <= MenuRecoveryPlan.MAX_RECOVERY_CLICKS);
    }

    @Test
    void countsExactClicksForMoveCount() {
        assertEquals(2, MenuRecoveryPlan.moveCountClicks(4, 4));
        assertEquals(3, MenuRecoveryPlan.moveCountClicks(4, 1));
        assertEquals(5, MenuRecoveryPlan.moveCountClicks(4, 3));
    }
}
