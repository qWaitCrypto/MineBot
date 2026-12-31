package dev.minebot.client.body;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

/** The legs keep their setting but walk after a pause only on one matching resume commit. */
class LegGrantsTest {
    private static MineBotClientBody.LegGrants installed() {
        MineBotClientBody.LegGrants legs = new MineBotClientBody.LegGrants();
        legs.install("legs-a", 0);
        return legs;
    }

    @Test void pauseThenStandLeavesNothingToResume() {
        MineBotClientBody.LegGrants legs = installed();
        legs.paused();
        assertTrue(legs.ask());
        legs.clear();
        assertFalse(legs.ask());
        assertEquals("no_legs", legs.grant("legs-a", 1, 0, "c1", true));
        assertFalse(legs.take());
    }

    @Test void pauseThenKeepResumesOnceOnlyAfterAMatchingCommit() {
        MineBotClientBody.LegGrants legs = installed();
        legs.paused();
        assertFalse(legs.take());
        assertTrue(legs.ask());
        assertFalse(legs.ask());
        assertFalse(legs.take());
        assertNull(legs.grant("legs-a", 1, 0, "c1", true));
        assertTrue(legs.take());
        assertFalse(legs.take());
        legs.paused();
        assertEquals("replayed", legs.grant("legs-a", 2, 0, "c1", true));
        assertNull(legs.grant("legs-a", 2, 0, "c2", true));
        assertTrue(legs.take());
    }

    @Test void aGrantForAnotherSettingPauseOrRevisionIsRefused() {
        MineBotClientBody.LegGrants legs = installed();
        legs.paused();
        legs.paused();
        assertEquals("old_pause", legs.grant("legs-a", 1, 0, "c1", true));
        assertEquals("policy_changed", legs.grant("legs-a", 2, 1, "c2", true));
        assertEquals("not_paused", legs.grant("legs-a", 2, 0, "c3", false));
        legs.install("legs-b", 0);
        legs.paused();
        assertEquals("old_setting", legs.grant("legs-a", 1, 0, "c4", true));
        assertFalse(legs.take());
    }

    @Test void aNewPauseSpendsAnUnusedGrant() {
        MineBotClientBody.LegGrants legs = installed();
        legs.paused();
        assertNull(legs.grant("legs-a", 1, 0, "c1", true));
        legs.paused();
        assertFalse(legs.take());
        assertTrue(legs.ask());
    }

    @Test void aScopeChangeRebindsAPausedSettingThatAsksAgainUnderIt() {
        MineBotClientBody.LegGrants legs = new MineBotClientBody.LegGrants();
        legs.install("legs-a", 1);
        legs.paused();
        assertTrue(legs.ask());
        legs.rebind(2);
        assertEquals("policy_changed", legs.grant("legs-a", 1, 1, "c1", true));
        assertTrue(legs.ask());
        assertFalse(legs.ask());
        assertNull(legs.grant("legs-a", 1, 2, "c2", true));
        assertTrue(legs.take());
    }

    @Test void aScopeChangeKeepsAGrantAlreadyTaken() {
        MineBotClientBody.LegGrants legs = installed();
        legs.paused();
        assertNull(legs.grant("legs-a", 1, 0, "c1", true));
        legs.rebind(1);
        assertFalse(legs.ask());
        assertTrue(legs.take());
    }

    @Test void timingSaysP95PerWindow() {
        MineBotClientBody.LegTiming timing = new MineBotClientBody.LegTiming();
        String said = null;
        for (int i = 1; i <= MineBotClientBody.LegTiming.WINDOW; i++) said = timing.add(i * 1000L);
        assertEquals("ticks=600 p50_us=301.0 p95_us=570.0 max_us=600.0", said);
        assertNull(timing.add(1000L));
    }
}
