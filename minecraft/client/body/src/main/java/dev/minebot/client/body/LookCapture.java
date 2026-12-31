package dev.minebot.client.body;

import com.google.gson.JsonObject;
import com.mojang.blaze3d.platform.NativeImage;
import net.minecraft.client.Minecraft;
import net.minecraft.client.Screenshot;
import net.minecraft.client.multiplayer.ClientLevel;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import javax.imageio.IIOImage;
import javax.imageio.ImageIO;
import javax.imageio.ImageWriteParam;
import java.awt.Color;
import java.awt.Font;
import java.awt.Graphics2D;
import java.awt.RenderingHints;
import java.awt.image.BufferedImage;
import java.awt.image.DataBufferInt;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;
import java.util.stream.Collectors;

/** Takes one tile per normal render frame, using the camera during extraction only. */
public final class LookCapture {
    private static final Logger LOG = LoggerFactory.getLogger("minebot-client-body");
    private static final long TIMEOUT_NS = TimeUnit.SECONDS.toNanos(5);
    // Leave room for the metadata and IPC envelope after Base64 encoding.
    private static final int MAX_JPEG_BYTES = (MineBotClientBody.MAX_FRAME - 1024) * 3 / 4;
    private static LookCapture pending;
    private static LookCapture extracting;
    private static LookCapture rendered;

    private final String mode;
    private final ClientLevel level;
    private final long deadline = System.nanoTime() + TIMEOUT_NS;
    private final Consumer<JsonObject> reply;
    private final List<NativeImage> images = new ArrayList<>();
    private List<LookViews.View> views;
    private String location;
    private String capturedAt;
    private boolean aligned;
    private boolean reading;
    private boolean encoding;

    private LookCapture(String mode, ClientLevel level, Consumer<JsonObject> reply) {
        this.mode = mode;
        this.level = level;
        this.reply = reply;
    }

    static void request(Minecraft client, String mode, Consumer<JsonObject> reply) {
        if (!List.of("first", "around", "faces").contains(mode)) {
            throw new IllegalArgumentException("invalid_look_mode");
        }
        if (client.level == null || client.player == null || client.getCameraEntity() != client.player) {
            throw new IllegalArgumentException("look_camera_unavailable");
        }
        expire();
        if (pending != null) throw new IllegalArgumentException("look_capture_busy");
        pending = new LookCapture(mode, client.level, reply);
    }

    static void disconnect() {
        if (pending != null) pending.fail("server_disconnected");
    }

    public static void beginExtract(Minecraft client, boolean renderLevel) {
        extracting = rendered = null;
        expire();
        LookCapture capture = pending;
        if (capture == null || capture.reading || capture.encoding || !renderLevel) return;
        if (client.level != capture.level || client.player == null || client.getCameraEntity() != client.player) {
            capture.fail("look_camera_unavailable");
            return;
        }
        if (capture.views == null) {
            var player = client.player;
            float yaw = player.getYRot();
            float pitch = player.getXRot();
            capture.views = LookViews.forMode(capture.mode, yaw, pitch);
            capture.location = String.format(Locale.ROOT,
                "Position (%.2f, %.2f, %.2f), dimension %s, player facing yaw %.1f°, pitch %.1f°",
                player.getX(), player.getY(), player.getZ(), capture.level.dimension().identifier(),
                LookViews.wrap(yaw), pitch);
            capture.capturedAt = Instant.now().toString();
        }
        capture.aligned = false;
        extracting = capture;
    }

    public static boolean isExtracting() {
        return extracting != null;
    }

    public static LookViews.View align(float cameraYaw, float cameraPitch) {
        LookCapture capture = extracting;
        if (capture == null) return null;
        capture.aligned = true;
        if (capture.mode.equals("first")) {
            // Preserve the vanilla first-person pose, including interpolation.
            capture.views = LookViews.forMode("first", cameraYaw, cameraPitch);
            return null;
        }
        return capture.views.get(capture.images.size());
    }

    public static void endExtract() {
        if (extracting != null && extracting.aligned) rendered = extracting;
        extracting = null;
    }

    public static void endRender(Minecraft client) {
        LookCapture capture = rendered;
        rendered = null;
        if (capture == null || capture != pending) return;
        capture.reading = true;
        try {
            Screenshot.takeScreenshot(client.getMainRenderTarget(), image ->
                client.execute(() -> capture.readback(client, image)));
        } catch (RuntimeException error) {
            LOG.warn("Look framebuffer readback failed", error);
            capture.fail("look_capture_failed");
        }
    }

    private void readback(Minecraft client, NativeImage image) {
        if (pending != this) {
            image.close();
            return;
        }
        images.add(image);
        reading = false;
        if (images.size() != views.size()) return;
        List<NativeImage> tiles = List.copyOf(images);
        images.clear();
        encoding = true;
        CompletableFuture.supplyAsync(() -> {
            try {
                return encode(tiles);
            } catch (IOException | RuntimeException error) {
                LOG.warn("Look image encoding failed", error);
                return rejected("look_capture_failed");
            } finally {
                tiles.forEach(NativeImage::close);
            }
        }).thenAccept(response -> client.execute(() -> {
            if (pending != this) return;
            pending = null;
            // A large socket reply should not hold up the client thread.
            CompletableFuture.runAsync(() -> reply.accept(response));
        }));
    }

    private JsonObject encode(List<NativeImage> tiles) throws IOException {
        int cols = switch (mode) { case "around" -> 2; case "faces" -> 3; default -> 1; };
        int rows = cols == 1 ? 1 : 2;
        NativeImage first = tiles.getFirst();
        double scale = cols == 1 ? 1.0 : Math.min(1.0,
            Math.min(640.0 / first.getWidth(), 360.0 / first.getHeight()));
        byte[] jpeg = jpeg(tiles, cols, rows, scale);
        if (cols > 1 && jpeg.length > MAX_JPEG_BYTES) jpeg = jpeg(tiles, cols, rows, scale * 0.75);
        if (jpeg.length > MAX_JPEG_BYTES) return rejected("look_image_too_large");
        JsonObject response = new JsonObject();
        response.addProperty("type", "look");
        response.addProperty("captured_at", capturedAt);
        response.addProperty("mime_type", "image/jpeg");
        response.addProperty("image_base64", Base64.getEncoder().encodeToString(jpeg));
        response.addProperty("text", location + "; tiles left-to-right, top-to-bottom: " + views.stream()
            .map(view -> String.format(Locale.ROOT, "%s (yaw %.1f°, pitch %.1f°)",
                view.label(), view.yaw(), view.pitch()))
            .collect(Collectors.joining(", ")));
        return response;
    }

    private byte[] jpeg(List<NativeImage> tiles, int cols, int rows, double scale) throws IOException {
        int width = Math.max(1, (int) Math.round(tiles.getFirst().getWidth() * scale));
        int height = Math.max(1, (int) Math.round(tiles.getFirst().getHeight() * scale));
        BufferedImage montage = new BufferedImage(width * cols, height * rows, BufferedImage.TYPE_INT_RGB);
        Graphics2D graphics = montage.createGraphics();
        try {
            graphics.setRenderingHint(RenderingHints.KEY_INTERPOLATION, RenderingHints.VALUE_INTERPOLATION_BILINEAR);
            graphics.setFont(new Font(Font.SANS_SERIF, Font.BOLD, 20));
            for (int index = 0; index < tiles.size(); index++) {
                NativeImage tile = tiles.get(index);
                int w = tile.getWidth();
                int h = tile.getHeight();
                BufferedImage pixels = new BufferedImage(w, h, BufferedImage.TYPE_INT_RGB);
                int[] rgb = ((DataBufferInt) pixels.getRaster().getDataBuffer()).getData();
                for (int row = 0; row < h; row++) {
                    for (int col = 0; col < w; col++) rgb[row * w + col] = tile.getPixel(col, row);
                }
                int x = (index % cols) * width;
                int y = (index / cols) * height;
                graphics.drawImage(pixels, x, y, width, height, null);
                String label = views.get(index).label();
                graphics.setColor(Color.BLACK);
                graphics.fillRect(x + 6, y + 6, graphics.getFontMetrics().stringWidth(label) + 12, 25);
                graphics.setColor(Color.WHITE);
                graphics.drawString(label, x + 12, y + 26);
            }
        } finally {
            graphics.dispose();
        }
        var writer = ImageIO.getImageWritersByFormatName("jpeg").next();
        var bytes = new ByteArrayOutputStream();
        try (var output = ImageIO.createImageOutputStream(bytes)) {
            var params = writer.getDefaultWriteParam();
            params.setCompressionMode(ImageWriteParam.MODE_EXPLICIT);
            params.setCompressionQuality(0.90F);
            writer.setOutput(output);
            writer.write(null, new IIOImage(montage, null, null), params);
        } finally {
            writer.dispose();
        }
        return bytes.toByteArray();
    }

    private static void expire() {
        if (pending != null && System.nanoTime() - pending.deadline >= 0) pending.fail("look_capture_timed_out");
    }

    private void fail(String reason) {
        pending = null;
        images.forEach(NativeImage::close);
        images.clear();
        reply.accept(rejected(reason));
    }

    private static JsonObject rejected(String reason) {
        JsonObject response = new JsonObject();
        response.addProperty("type", "rejected");
        response.addProperty("reason", reason);
        return response;
    }
}
