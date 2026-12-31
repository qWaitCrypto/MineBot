package dev.minebot.client.body;

import java.util.Arrays;
import java.util.List;
import java.util.function.BiPredicate;

/** Which source unit goes on each grid requirement of a craft. */
final class CraftCellAssignment {
    private CraftCellAssignment() {}

    /**
     * cells.get(r) is the grid cell of requirement r, one requirement per cell per craft;
     * accepts says a unit fits a requirement and sameKind that two units stack. A cell takes
     * one kind for every craft: a second kind put on a filled cell swaps the first back out
     * and leaves the grid with fewer crafts and a residue. Null when no such assignment exists.
     */
    static int[] assign(List<Integer> cells, int units, BiPredicate<Integer, Integer> accepts,
                        BiPredicate<Integer, Integer> sameKind) {
        int[] assigned = new int[cells.size()];
        Arrays.fill(assigned, -1);
        return assign(cells, units, accepts, sameKind, 0, assigned, new boolean[units]) ? assigned : null;
    }

    private static boolean assign(List<Integer> cells, int units, BiPredicate<Integer, Integer> accepts,
                                  BiPredicate<Integer, Integer> sameKind, int requirement, int[] assigned, boolean[] used) {
        if (requirement >= cells.size()) return true;
        int onCell = -1;
        for (int earlier = 0; earlier < requirement && onCell < 0; earlier++) {
            if (cells.get(earlier).equals(cells.get(requirement))) onCell = assigned[earlier];
        }
        for (int unit = 0; unit < units; unit++) {
            if (used[unit] || !accepts.test(requirement, unit)) continue;
            if (onCell >= 0 && !sameKind.test(onCell, unit)) continue;
            used[unit] = true;
            assigned[requirement] = unit;
            if (assign(cells, units, accepts, sameKind, requirement + 1, assigned, used)) return true;
            used[unit] = false;
        }
        return false;
    }
}
