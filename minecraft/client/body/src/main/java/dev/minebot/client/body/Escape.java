package dev.minebot.client.body;

import baritone.api.pathing.movement.ActionCosts;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.PriorityQueue;

/**
 * Reachability in movement ticks, each move priced as the walk's own path finder prices it (Price). Of the cells
 * reached, the one least struck (Harm), then seen by fewer shooters, then the greatest separation net of traversal risk.
 */
final class Escape {
    static final int BUDGET_TICKS = 40;
    static boolean walkOff(int fromY, int toY, double safeFall) {
        return fromY - toY <= safeFall;
    }

    // Landing in water far below can save health while losing the entire
    // worksite. Only compare footing here, never predict a lethal hit from it.
    static boolean unsupported(double safeFall, java.util.function.IntPredicate openBelow) {
        for (int depth = 1; depth <= safeFall + 1; depth++)
            if (!openBelow.test(depth)) return false;
        return true;
    }

    record Cell(int x, int y, int z) {}
    record Threat(double x, double y, double z, double vx, double vy, double vz) {}
    /** The first edge out of the start cell. held names what at the start stops it (a cobweb at the feet), null when nothing does. */
    record Step(Cell from, Cell to, String movement, String held) {}
    record Candidate(Cell to, double ticks, Step first, double price, boolean exposedBack) {
        Candidate(Cell to, double ticks, Step first, double price) { this(to, ticks, first, price, false); }
        double cost() { return ticks + price; }
    }
    interface Edges { void edge(Cell to, double ticks, String movement); }
    interface Graph { void expand(Cell from, Edges add); }
    /** The start judgment: what in the start cell stops this first step, or null. */
    interface Start { String holds(Cell from, Cell to, String movement); }
    /** How many blocks of water stand over the head of a Body in this cell; 0 when its head is in the air. */
    interface Depth { int under(Cell at); }
    static final Depth DRY = at -> 0;
    /**
     * What the walk's path finder adds for moving into a cell (Baritone's Avoidance.CellCost: the cell priced from the
     * exposure strikes and the posture), given the ticks by when the Body has stepped on from it. COST_INF refuses
     * the edge. A finite price ranks paths and does not advance either the threat forecast or the movement clock.
     */
    interface Price { double extraTicks(Cell to, double leaveTicks); }
    static final Price UNPRICED = (to, leaveTicks) -> 0.0;
    /** The health the hardest strike that can land on a Body standing in this cell takes (the exposure strike table); 0 for none. */
    interface Harm { double at(Cell cell); }
    static final Harm UNHARMED = cell -> 0.0;
    /** How many ranged attackers have a direct shot at this position from where they are now. */
    interface Lines { int at(Cell cell); }
    static final Lines NO_LINES = cell -> 0;

    private record State(Cell cell, boolean held) {}

    /**
     * The squared distance to the nearest threat. For a retreat count only height already separating us. An enemy
     * twelve blocks overhead is not underfoot, but dropping below an enemy cannot buy extra clearance.
     */
    private static double separation2(Cell at, List<Threat> threats, double ticks, Cell start) {
        double nearest = Double.POSITIVE_INFINITY;
        for (Threat t : threats) {
            double dx = at.x + .5 - t.x - ticks * t.vx;
            double dy = at.y - t.y - ticks * t.vy;
            if (start != null) dy = Math.min(Math.abs(dy), Math.abs(start.y - t.y));
            double dz = at.z + .5 - t.z - ticks * t.vz;
            nearest = Math.min(nearest, dx * dx + dy * dy + dz * dz);
        }
        return nearest;
    }

    /** At equal exposure, prefer room behind the player in the direction
     * of a shove. This is footing, not a forecast of an explosion or a veto. */
    interface Drop { boolean at(Cell beside); }

    static boolean exposedBack(Cell cell, List<Threat> threats, Drop drop) {
        for (Threat threat : threats) {
            double dx = cell.x + .5 - threat.x, dz = cell.z + .5 - threat.z;
            // A diagonal push can cross either edge first. Rounding a
            // heading to the dominant axis left the player on the other rim.
            int x = (int) Math.signum(dx), z = (int) Math.signum(dz);
            if (x != 0 && drop.at(new Cell(cell.x + x, cell.y, cell.z))) return true;
            if (z != 0 && drop.at(new Cell(cell.x, cell.y, cell.z + z))) return true;
            if (x != 0 && z != 0 && drop.at(new Cell(cell.x + x, cell.y, cell.z + z))) return true;
        }
        return false;
    }

    // During a running escape the player may drift past the chosen footing.
    // Distance from that transient position alone cannot justify trading
    // solid backing for an exposed rim. A real reduction in fire still counts.
    static boolean keepFooting(Cell goal, Cell next, List<Threat> threats, Drop drop, Harm harm, Lines shots) {
        return !goal.equals(next) && exposedBack(next, threats, drop) && !exposedBack(goal, threats, drop)
            && harm.at(next) >= harm.at(goal) && shots.at(next) >= shots.at(goal);
    }

    private record End(double harm, int lines, double gap, boolean exposed, double netTicks) {
        End consider(Cell cell, double strike, double distance, double price, Lines shots, End origin,
                     List<Threat> threats, Drop drop) {
            // Every candidate still has to improve on the original position.
            if (strike > harm || (strike == origin.harm && distance < origin.gap)) return this;
            // Compare equal refuges in the same units as the walk. Never
            // subtract a toll from actual clearance or veto the only exit.
            double net = Math.sqrt(distance) * ActionCosts.SPRINT_ONE_BLOCK_COST - price;
            if (strike == harm && lines == 0 && !exposed && net <= netTicks) return this;
            int open = shots.at(cell);
            if (strike == origin.harm && (open > origin.lines || open == origin.lines && distance <= origin.gap))
                return this;
            if (strike == harm && open > lines) return this;
            boolean edge = exposedBack(cell, threats, drop);
            if (strike < harm || open < lines || (exposed != edge ? exposed : net > netTicks))
                return new End(strike, open, distance, edge, net);
            return this;
        }
    }

    /**
     * The best cell reached through a first step the start allows. When every way out begins with a step the start
     * holds, the best cell behind a held step, so the step that holds the Body is said; null when no cell gains
     * distance. One search: a cell reached behind a held step never hides the same cell reached through a free one.
     */
    static Candidate find(Cell start, List<Threat> threats, double budget, Graph graph, Start judge) {
        return find(start, threats, budget, graph, judge, DRY);
    }

    /**
     * As above, and never to a cell deeper under water than the start: a way out that gains distance by sinking
     * trades the threat for drowning. Such cells are still passed through on the way to a shallower one.
     */
    static Candidate find(Cell start, List<Threat> threats, double budget, Graph graph, Start judge, Depth depth) {
        return find(start, threats, budget, graph, judge, depth, UNPRICED, UNHARMED);
    }

    /**
     * As above, each move priced as the walk's path finder prices it (a cell it refuses is never gone through), and
     * of the cells reached the least struck, then the greatest net separation: a cell must be better than the start by that measure.
     */
    static Candidate find(Cell start, List<Threat> threats, double budget, Graph graph, Start judge, Depth depth,
                          Price price, Harm harm) {
        return find(start, threats, budget, graph, judge, depth, price, harm, NO_LINES);
    }

    static Candidate find(Cell start, List<Threat> threats, double budget, Graph graph, Start judge, Depth depth,
                          Price price, Harm harm, Lines shots) {
        return find(start, threats, budget, graph, judge, depth, price, harm, shots, at -> false);
    }

    static Candidate find(Cell start, List<Threat> threats, double budget, Graph graph, Start judge, Depth depth,
                          Price price, Harm harm, Lines shots, Drop drop) {
        return find(start, threats, budget, graph, judge, depth, price, harm, shots, drop, null);
    }

    static Candidate find(Cell start, List<Threat> threats, double budget, Graph graph, Start judge, Depth depth,
                          Price price, Harm harm, Lines shots, Drop drop, Cell ongoing) {
        int startDepth = depth.under(start);
        var queue = new PriorityQueue<>(Comparator.comparingDouble(Candidate::cost).thenComparingDouble(Candidate::ticks));
        var fastest = new HashMap<State, Double>();
        queue.add(new Candidate(start, 0, null, 0));
        End origin = new End(harm.at(start), shots.at(start), separation2(start, threats, 0, start), true, Double.NEGATIVE_INFINITY);
        End best = origin, bestHeld = origin;
        Candidate chosen = null, chosenHeld = null, underway = null;
        End underwayEnd = origin;
        while (!queue.isEmpty()) {
            Candidate here = queue.remove();
            boolean held = here.first != null && here.first.held != null;
            // Settled paths are cheaper. A later, faster approach to the same junction may still be
            // the only one that can reach cover in time. Keep it until a cheaper path is also as fast.
            State at = new State(here.to, held);
            if (here.ticks >= fastest.getOrDefault(at, Double.POSITIVE_INFINITY)) continue;
            fastest.put(at, here.ticks);
            // Only credit distance the retreat gains itself.
            double gap = Math.min(separation2(here.to, threats, here.ticks, start), separation2(here.to, threats, 0, start));
            if (depth.under(here.to) <= startDepth && !here.to.equals(start)) {
                // Revalidate the committed step in this search, including its start,
                // occupancy, depth, and whether it still improves on standing here.
                if (!held && here.to.equals(ongoing) && here.first.to.equals(ongoing)) {
                    underwayEnd = origin.consider(here.to, harm.at(here.to), gap, here.price, shots, origin, threats, drop);
                    if (underwayEnd != origin) underway = here;
                }
                End previous = held ? bestHeld : best;
                End next = previous.consider(here.to, harm.at(here.to), gap, here.price, shots, origin, threats, drop);
                if (next != previous && !held) {
                    best = next;
                    chosen = here;
                } else if (next != previous) {
                    bestHeld = next;
                    chosenHeld = here;
                }
            }
            if (here.ticks >= budget) continue;
            graph.expand(here.to, (to, cost, movement) -> {
                double ticks = here.ticks + cost;
                if (!(cost > 0 && ticks <= budget)) return;
                Step first = here.first != null ? here.first : new Step(start, to, movement, judge.holds(start, to, movement));
                var state = new State(to, first.held != null);
                if (ticks >= fastest.getOrDefault(state, Double.POSITIVE_INFINITY)) return;
                // Never cross an occupied cell on the way to a clear destination.
                if (separation2(to, threats, ticks, null) < 1 || separation2(to, threats, 0, null) < 1) return;
                double extra = price.extraTicks(to, ticks + cost);
                if (!(cost + extra < baritone.api.pathing.movement.ActionCosts.COST_INF)) return;
                queue.add(new Candidate(to, ticks, first, here.price + extra));
            });
        }
        if (chosen == null) return chosenHeld;
        // Finish one useful step instead of swapping it for another single
        // step on clearance alone. Longer routes still extend at running speed.
        if (underway != null && chosen.to.equals(chosen.first.to)
            && best.harm == underwayEnd.harm && best.lines == underwayEnd.lines
            && best.exposed == underwayEnd.exposed && underway.price <= chosen.price) {
            chosen = underway;
        }
        return best.exposed ? new Candidate(chosen.to, chosen.ticks, chosen.first, chosen.price, true) : chosen;
    }

    static String stopReason(boolean open, boolean expired) {
        return !open ? "escape_blocked" : expired ? "deadline_exceeded" : null;
    }
}
