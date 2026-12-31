package dev.minebot.client.body;

/**
 * Measure a return to the active scope along its bound route.
 *
 * A bound version is one path the client executes whose end cell lies in R. Its length L is in cell
 * edges, |dx|+|dy|+|dz| summed over the movements left after the last path cell the feet really entered.
 * Entering a later cell of the path completes segments and must leave L strictly shorter. A new path (a
 * replan) is bound as the next version only when it ends in R and is no longer than L now, so a replan
 * never resets L. Going back along the route, staying off it, or entering no new cell for too long closes
 * the route as blocked. Once a sample has d = 0 the route is spent (that entry is its last segment when the
 * cell is on the path): the box rules apply again.
 */
final class ReturnRoute {
    static final String UNIT = "cell_edges";
    /** Ticks the feet may stay in cells off the route (a jump's top, a slide) before the route is lost. */
    static final int OFF_ROUTE_TICKS = 20;
    /** Ticks with no new path cell entered (or, at first, no path bound) before the route counts as stalled. */
    static final int STALL_TICKS = 200;

    /** One route fact: bind, replan, segment, inside, or closed with why. */
    record Step(String op, int version, int segment, int segments, int lFrom, int lTo, String why) {
        boolean closes() {
            return op.equals("closed");
        }
    }

    final String id;
    int version;
    int entered;
    /** L now, in cell edges; -1 while no version was bound. */
    int remaining = -1;
    boolean inside;
    boolean closed;
    /** Why the route closed, once it did. */
    String why;
    private Object path;
    private int[][] cells;
    private long progressTick;
    private int offTicks;

    ReturnRoute(String id, long tick) {
        this.id = id;
        this.progressTick = tick;
    }

    /** A version is bound and the route is still being walked. */
    boolean bound() {
        return cells != null && !inside && !closed;
    }

    int[] end() {
        return cells == null ? null : cells[cells.length - 1];
    }

    int segments() {
        return cells == null ? 0 : cells.length - 1;
    }

    /**
     * The path the client executes now, its cells and the index the feet are at on it. The same path
     * again changes nothing; a new one is bound as the next version, or closes the route.
     */
    Step offer(Object path, int[][] cells, int at, boolean endInside, long tick) {
        if (closed || inside || path == null || path == this.path || cells.length == 0) return null;
        int start = Math.max(0, Math.min(at, cells.length - 1));
        int length = length(cells, start);
        if (!endInside) return close("route_end_outside", length);
        if (remaining >= 0 && length > remaining) return close("route_longer", length);
        String op = this.cells == null ? "bind" : "replan";
        int from = remaining;
        this.path = path;
        this.cells = cells;
        version++;
        entered = start;
        remaining = length;
        offTicks = 0;
        return new Step(op, version, entered, segments(), from, length, null);
    }

    /** One sample of the feet at cell (x, y, z), d from R; a segment, inside, closed, or null. */
    Step sample(int x, int y, int z, int d, long tick) {
        if (closed || inside) return null;
        if (d == 0) {
            // In R: the entry is the route's last completed segment when it is a later cell of the path.
            int from = remaining;
            for (int k = cells == null ? -1 : cells.length - 1; k > entered; k--) {
                if (same(cells[k], x, y, z)) {
                    entered = k;
                    remaining = length(cells, k);
                    break;
                }
            }
            inside = true;
            return new Step("inside", version, entered, segments(), from, remaining, null);
        }
        if (cells == null) {
            return tick - progressTick > STALL_TICKS ? close("route_unbound", -1) : null;
        }
        for (int k = cells.length - 1; k > entered; k--) {
            if (same(cells[k], x, y, z)) {
                int to = length(cells, k);
                if (to >= remaining) return close("route_not_shorter", to);
                Step step = new Step("segment", version, k, segments(), remaining, to, null);
                entered = k;
                remaining = to;
                progressTick = tick;
                offTicks = 0;
                return step;
            }
        }
        for (int k = 0; k < entered; k++) {
            if (same(cells[k], x, y, z) && !same(cells[entered], x, y, z)) return close("route_deviated", remaining);
        }
        if (onRoute(x, y, z)) offTicks = 0;
        else if (++offTicks > OFF_ROUTE_TICKS) return close("route_deviated", remaining);
        if (tick - progressTick > STALL_TICKS) return close("route_stalled", remaining);
        return null;
    }

    Step close(String why, int length) {
        closed = true;
        this.why = why;
        return new Step("closed", version, entered, segments(), remaining, length, why);
    }

    /** The cell the feet entered last, or in the box spanned by it and the next one (a jump's top, a step down). */
    private boolean onRoute(int x, int y, int z) {
        int[] from = cells[entered];
        if (same(from, x, y, z)) return true;
        if (entered + 1 >= cells.length) return false;
        int[] to = cells[entered + 1];
        return within(x, from[0], to[0], 0) && within(y, from[1], to[1], 1) && within(z, from[2], to[2], 0);
    }

    private static boolean within(int p, int a, int b, int above) {
        return p >= Math.min(a, b) && p <= Math.max(a, b) + above;
    }

    private static boolean same(int[] cell, int x, int y, int z) {
        return cell[0] == x && cell[1] == y && cell[2] == z;
    }

    /** Cell edges from cells[from] to the end. */
    static int length(int[][] cells, int from) {
        int sum = 0;
        for (int i = Math.max(0, from); i + 1 < cells.length; i++) {
            sum += Math.abs(cells[i + 1][0] - cells[i][0]) + Math.abs(cells[i + 1][1] - cells[i][1])
                + Math.abs(cells[i + 1][2] - cells[i][2]);
        }
        return sum;
    }
}
