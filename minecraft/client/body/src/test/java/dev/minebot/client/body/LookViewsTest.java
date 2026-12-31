package dev.minebot.client.body;

import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;

final class LookViewsTest {
    @Test
    void firstPersonKeepsPitchAndLabelsTheClosestCompassPoint() {
        assertEquals(List.of(new LookViews.View("E", -105, 32)), LookViews.forMode("first", 255, 32));
    }

    @Test
    void aroundStepsClockwiseFromTheCurrentYawAtTheHorizon() {
        assertEquals(List.of(new LookViews.View("S", 15, 0), new LookViews.View("W", 105, 0),
            new LookViews.View("N", -165, 0), new LookViews.View("E", -75, 0)),
            LookViews.forMode("around", 15, -30));
    }

    @Test
    void facesUsesLevelSidesAndBothPolesInTileOrder() {
        assertEquals(List.of(new LookViews.View("front", -170, 0), new LookViews.View("back", 10, 0),
            new LookViews.View("left", 100, 0), new LookViews.View("right", -80, 0),
            new LookViews.View("up", -170, -90), new LookViews.View("down", -170, 90)),
            LookViews.forMode("faces", -170, 50));
    }
}
