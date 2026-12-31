package dev.minebot.client.body;

/**
 * The fixed soft scope: a closed box of foot cells in one
 * dimension. It watches outward transitions of the ordinary motion, never the state of being
 * outside: a sample farther out than the one before stops that motion once, and so does a gap
 * between samples longer than watch_ms, since what happened in it was not seen.
 */
final class ScopeMonitor {
    /** A closed box of foot cells, integer endpoints inclusive, in one dimension. */
    record Region(String dimension, int[] lo, int[] hi) {
        /** d(p, R): per axis, how far the cell lies past the box's nearer face, summed. */
        int distance(int x, int y, int z) {
            return gap(x, lo[0], hi[0]) + gap(y, lo[1], hi[1]) + gap(z, lo[2], hi[2]);
        }

        private static int gap(int p, int lo, int hi) {
            return Math.max(Math.max(lo - p, 0), p - hi);
        }
    }

    /** Why a watched motion is stopped: an outward step (dFrom to dTo), or samples gapMs apart (missed). */
    record Stop(boolean missed, int dFrom, int dTo, long gapMs, int maxD) {}

    int policyRev;
    Region region;
    long watchMs = 1000;
    private String motion;
    private int prevD;
    private long prevNanos;
    private int maxD;
    private boolean stopped;

    /** A new scope, or none when region is null; the watch starts afresh. */
    void set(int policyRev, Region region, long watchMs) {
        this.policyRev = policyRev;
        this.region = region;
        this.watchMs = watchMs;
        forget();
    }

    boolean active() {
        return region != null;
    }

    /** No motion is watched now (none runs, an instinct holds the Body, another dimension). */
    void forget() {
        motion = null;
    }

    /**
     * One sample of the motion running now at distance d. A new motion is only a baseline. Returns
     * the stop once per motion: prev 0 and d above 0, prev above 0 and d above prev, or a gap over watch_ms.
     */
    Stop sample(String motion, int d, long nanos) {
        return sample(motion, d, nanos, false);
    }

    /**
     * The same sample for a dedicated return walking a bound route (byRoute): its outward steps are judged by
     * the route's remaining length (ReturnRoute), so only a missed stretch stops it here.
     */
    Stop sample(String motion, int d, long nanos, boolean byRoute) {
        if (!motion.equals(this.motion)) {
            this.motion = motion;
            prevD = d;
            prevNanos = nanos;
            maxD = d;
            stopped = false;
            return null;
        }
        int from = prevD;
        long gapMs = (nanos - prevNanos) / 1_000_000;
        prevD = d;
        prevNanos = nanos;
        maxD = Math.max(maxD, d);
        if (stopped) return null;
        if (gapMs > watchMs) {
            stopped = true;
            return new Stop(true, from, d, gapMs, maxD);
        }
        if (!byRoute && ((from == 0 && d > 0) || (from > 0 && d > from))) {
            stopped = true;
            return new Stop(false, from, d, 0, maxD);
        }
        return null;
    }

    /** After a stop, the Body until it settles: still horizontally, or 20 ticks on. */
    static final class Landing {
        final String motion;
        final String actionId;
        final int policyRev;
        final Region region;
        int maxD;
        private double x;
        private double z;
        private int ticks;

        Landing(String motion, String actionId, int policyRev, Region region, int maxD, double x, double z) {
            this.motion = motion;
            this.actionId = actionId;
            this.policyRev = policyRev;
            this.region = region;
            this.maxD = maxD;
            this.x = x;
            this.z = z;
        }

        /** One tick at (x, z) and distance d (negative: not in the region's dimension); true once settled. */
        boolean settle(double x, double z, int d) {
            if (d >= 0) maxD = Math.max(maxD, d);
            double step = Math.hypot(x - this.x, z - this.z);
            this.x = x;
            this.z = z;
            ticks++;
            return (ticks >= 2 && step < 0.01) || ticks >= 20;
        }
    }
}
