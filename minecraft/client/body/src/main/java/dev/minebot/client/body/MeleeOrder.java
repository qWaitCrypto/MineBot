package dev.minebot.client.body;

import com.google.gson.JsonObject;

/** The Agent's order for an engagement. Requests from older clients omit the field. */
enum MeleeOrder {
    CREEPER_LAST, NEAREST;

    static MeleeOrder from(JsonObject params) {
        return params != null && params.has("melee_order") && "nearest".equals(params.get("melee_order").getAsString())
            ? NEAREST : CREEPER_LAST;
    }

    /** Under creeper_last a creeper inside reach takes a charged blow, which knocks it out of its blast. */
    boolean strikesSelfDestructorInReach() {
        return this == CREEPER_LAST;
    }

    boolean prefersShooter() {
        return this == CREEPER_LAST;
    }

    boolean standingSweepIncludes(boolean selfDestructs) {
        return this == NEAREST || !selfDestructs;
    }

    double rank(double distance, boolean selfDestructs, double radius) {
        // A second group starts strictly beyond the farthest eligible first-group candidate.
        return this == CREEPER_LAST && selfDestructs ? Math.nextUp(radius) + distance : distance;
    }
}
