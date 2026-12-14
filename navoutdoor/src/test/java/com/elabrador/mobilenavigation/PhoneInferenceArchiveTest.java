package com.elabrador.mobilenavigation;

import com.elabrador.mobilenavigation.archive.NavigationArchive;
import org.json.JSONArray;
import org.json.JSONObject;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

import java.io.File;
import java.io.InputStream;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Map;
import java.util.Random;
import java.util.function.LongSupplier;
import java.util.zip.ZipFile;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;

public class PhoneInferenceArchiveTest {
    @Rule public final TemporaryFolder temporaryFolder = new TemporaryFolder();

    @Test public void exportedPngPreservesEveryRgbByteAndSharesTheInferenceIdentity() throws Exception {
        int width = MonocularDepth.WIDTH;
        int height = MonocularDepth.HEIGHT;
        byte[] rgb = new byte[width * height * 3];
        new Random(2026).nextBytes(rgb);
        float[] depth = new float[width * height];
        Class<?> storeType = Class.forName("com.elabrador.mobilenavigation.archive.ArchiveStore");
        Constructor<?> constructor = storeType.getDeclaredConstructor(File.class, LongSupplier.class);
        constructor.setAccessible(true);
        Method begin = storeType.getDeclaredMethod("begin", String.class, JSONObject.class);
        begin.setAccessible(true);
        Field storeField = NavigationArchive.class.getDeclaredField("store");
        storeField.setAccessible(true);
        Object previousStore = storeField.get(null);
        try (AutoCloseable store = (AutoCloseable) constructor.newInstance(temporaryFolder.newFolder(),
                (LongSupplier) System::nanoTime)) {
            storeField.set(null, store);
            String id = (String) begin.invoke(store, "phone_inference_test", NavigationRecording.startMetadata());
            NavigationRecording.CameraSegment segment = new NavigationRecording.CameraSegment(
                    id, NavigationRecording.PHONE, 1, 2000L);
            FrameEvidence evidence = new FrameEvidence(2.001, 1, 2001, segment, 77, 2_001_234_567L);
            InferenceInputRecorder.offerPhone(rgb, depth, 190.5f, 191.5f, 220.0f, 168.25f, evidence);
            NavigationRecording.semantic(new int[]{13, 64}, new float[]{0.25f, 1f}, 2, 1, evidence);
            InferenceInputRecorder.finish();
            NavigationArchive.finish("finished");
            assertTrue(NavigationArchive.awaitIdle(10_000));

            try (ZipFile zip = new ZipFile(NavigationArchive.exportZip(id))) {
                JSONObject manifest;
                try (InputStream stream = zip.getInputStream(zip.getEntry("manifest.json"))) {
                    manifest = new JSONObject(new String(stream.readAllBytes(), StandardCharsets.UTF_8));
                }
                JSONArray files = manifest.getJSONArray("files");
                Map<String, JSONObject> pair = new HashMap<>();
                for (int i = 0; i < files.length(); i++) {
                    JSONObject file = files.getJSONObject(i);
                    JSONObject metadata = file.optJSONObject("metadata");
                    if (metadata != null && evidence.inferenceId.equals(metadata.optString("inference_id"))) {
                        assertEquals(evidence.cameraFrameNumber, metadata.getLong("camera_frame_number"));
                        assertEquals(evidence.captureNanos, metadata.getLong("capture_elapsed_ns"));
                        assertEquals(NavigationRecording.PHONE, metadata.getString("camera_source"));
                        pair.put(file.getString("type"), file);
                    }
                }
                assertEquals(4, pair.size());
                assertNotNull(pair.get("semantic_labels"));
                assertNotNull(pair.get("semantic_confidence"));
                JSONObject image = pair.get("inference_rgb");
                assertNotNull(image);
                assertEquals("png", image.getJSONObject("metadata").getString("format"));
                assertEquals("rgb8", image.getJSONObject("metadata").getString("pixel_format"));
                for (JSONObject file : new JSONObject[]{image, pair.get("phone_metric_depth")}) {
                    JSONObject metadata = file.getJSONObject("metadata");
                    assertEquals(width, metadata.getInt("width"));
                    assertEquals(height, metadata.getInt("height"));
                    assertEquals(190.5, metadata.getDouble("fx_px"), 0);
                    assertEquals(191.5, metadata.getDouble("fy_px"), 0);
                    assertEquals(220.0, metadata.getDouble("cx_px"), 0);
                    assertEquals(168.25, metadata.getDouble("cy_px"), 0);
                }
                String path = image.getString("path");
                assertTrue(path.endsWith(".png"));
                try (InputStream stream = zip.getInputStream(zip.getEntry(path))) {
                    assertArrayEquals(rgb, decodeWithHostImageIo(stream, width, height));
                }
            }
        } finally {
            storeField.set(null, previousStore);
        }
    }

    private static byte[] decodeWithHostImageIo(InputStream stream, int width, int height) throws Exception {
        // Android's test compile classpath lacks java.desktop. ImageIO is available on the host JVM.
        Object decoded = Class.forName("javax.imageio.ImageIO").getMethod("read", InputStream.class)
                .invoke(null, stream);
        assertNotNull(decoded);
        Class<?> imageType = Class.forName("java.awt.image.BufferedImage");
        assertEquals(width, imageType.getMethod("getWidth").invoke(decoded));
        assertEquals(height, imageType.getMethod("getHeight").invoke(decoded));
        Method getRgb = imageType.getMethod("getRGB", int.class, int.class, int.class, int.class,
                int[].class, int.class, int.class);
        int[] pixels = (int[]) getRgb.invoke(decoded, 0, 0, width, height, null, 0, width);
        byte[] rgb = new byte[pixels.length * 3];
        int offset = 0;
        for (int pixel : pixels) {
            rgb[offset++] = (byte) (pixel >> 16);
            rgb[offset++] = (byte) (pixel >> 8);
            rgb[offset++] = (byte) pixel;
        }
        return rgb;
    }
}
