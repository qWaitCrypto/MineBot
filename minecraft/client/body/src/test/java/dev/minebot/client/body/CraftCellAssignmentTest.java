package dev.minebot.client.body;

import java.util.List;
import java.util.Set;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;

class CraftCellAssignmentTest {
    private static int[] assign(List<Integer> cells, List<Set<String>> wants, List<String> units) {
        return CraftCellAssignment.assign(cells, units.size(),
            (requirement, unit) -> wants.get(requirement).contains(units.get(unit)),
            (a, b) -> units.get(a).equals(units.get(b)));
    }

    @Test
    void twoKindsForTwoCellsGoOneKindToACell() {
        Set<String> planks = Set.of("oak_planks", "birch_planks");
        List<String> units = List.of("oak_planks", "oak_planks", "birch_planks", "birch_planks");
        int[] assigned = assign(List.of(0, 1, 0, 1), List.of(planks, planks, planks, planks), units);
        assertNotNull(assigned);
        assertEquals(units.get(assigned[0]), units.get(assigned[2]));
        assertEquals(units.get(assigned[1]), units.get(assigned[3]));
    }

    @Test
    void twoFuelKindsForOneCellAcrossCraftsAreRefused() {
        Set<String> fuel = Set.of("coal", "charcoal");
        Set<String> stick = Set.of("stick");
        assertNull(assign(List.of(0, 1, 0, 1), List.of(fuel, stick, fuel, stick),
            List.of("stick", "stick", "charcoal", "coal")));
    }
}
