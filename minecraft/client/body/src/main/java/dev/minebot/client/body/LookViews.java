package dev.minebot.client.body;

import java.util.List;

/** Minecraft yaw is zero at south and increases toward west. */
public final class LookViews {
    private LookViews() {}

    public record View(String label, float yaw, float pitch) {}

    static List<View> forMode(String mode, float yaw, float pitch) {
        return switch (mode) {
            case "first" -> List.of(new View(compass(yaw), wrap(yaw), pitch));
            case "around" -> List.of(horizontal(yaw), horizontal(yaw + 90),
                horizontal(yaw + 180), horizontal(yaw + 270));
            case "faces" -> List.of(
                new View("front", wrap(yaw), 0), new View("back", wrap(yaw + 180), 0),
                new View("left", wrap(yaw - 90), 0), new View("right", wrap(yaw + 90), 0),
                new View("up", wrap(yaw), -90), new View("down", wrap(yaw), 90));
            default -> throw new IllegalArgumentException("invalid_look_mode");
        };
    }

    static float wrap(float yaw) {
        float angle = yaw % 360;
        return angle >= 180 ? angle - 360 : angle < -180 ? angle + 360 : angle;
    }

    private static View horizontal(float yaw) {
        return new View(compass(yaw), wrap(yaw), 0);
    }

    private static String compass(float yaw) {
        return switch (Math.floorMod(Math.round(wrap(yaw) / 90), 4)) {
            case 0 -> "S";
            case 1 -> "W";
            case 2 -> "N";
            default -> "E";
        };
    }
}
