package com.elabrador.mobilenavigation;

import android.app.Activity;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.os.Bundle;
import android.os.SystemClock;
import android.util.Log;
import android.view.WindowManager;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;

/** Shell-started debug entry point using the same preprocessor and NPU model as navigation. */
public final class SwinlDatasetActivity extends Activity {
    private static final String TAG = "SwinlDataset";

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        TextView label = new TextView(this);
        label.setText("Swin-L NPU 数据集测试正在运行");
        setContentView(label);
        if (state == null) new Thread(() -> runDataset(label), "swinl-dataset").start();
    }

    private void runDataset(TextView label) {
        File root = new File(getFilesDir(), "swinl-dataset");
        try {
            JSONObject manifest = new JSONObject(new String(Files.readAllBytes(
                    new File(root, "manifest.json").toPath()), StandardCharsets.UTF_8));
            JSONArray samples = manifest.getJSONArray("samples");
            File output = new File(root, "masks");
            if (!output.isDirectory() && !output.mkdirs()) throw new IllegalStateException("masks");
            long init = SystemClock.elapsedRealtimeNanos();
            try (SwinlNpuEngine engine = SwinlNpuEngine.open(this)) {
                double load = secondsSince(init);
                String first = samples.getJSONObject(0).getString("name");
                JSONObject warmup = infer(engine, new File(root, "images/" + first));
                JSONArray records = new JSONArray();
                long start = SystemClock.elapsedRealtimeNanos();
                for (int i = 0; i < samples.length(); i++) {
                    String name = samples.getJSONObject(i).getString("name");
                    JSONObject row = infer(engine, new File(root, "images/" + name));
                    byte[] mask = new byte[engine.mask.length];
                    for (int pixel = 0; pixel < mask.length; pixel++) {
                        int id = engine.mask[pixel];
                        if (id < 0 || id >= 15) throw new IllegalStateException("unexpected class " + id);
                        mask[pixel] = (byte) id;
                    }
                    try (FileOutputStream file = new FileOutputStream(new File(output, name + ".bin"))) {
                        file.write(mask);
                    }
                    records.put(row);
                    if (i == 0 || (i + 1) % 10 == 0) {
                        Log.i(TAG, (i + 1) + "/" + samples.length() + " elapsed_s=" + secondsSince(start));
                    }
                }
                JSONObject result = new JSONObject().put("ok", true).put("load_s", load)
                        .put("wall_s", secondsSince(start)).put("warmup", warmup).put("records", records);
                Files.write(new File(root, "run.json").toPath(), result.toString(2).getBytes(StandardCharsets.UTF_8));
                Log.i(TAG, "Complete " + samples.length() + " images");
                runOnUiThread(() -> label.setText("Swin-L NPU 数据集测试已完成"));
            }
        } catch (Exception error) {
            Log.e(TAG, "Dataset run failed", error);
            runOnUiThread(() -> label.setText(error.toString()));
        }
    }

    private static JSONObject infer(SwinlNpuEngine engine, File file) throws Exception {
        long begin = SystemClock.elapsedRealtimeNanos();
        Bitmap bitmap = BitmapFactory.decodeFile(file.getPath());
        if (bitmap == null) throw new IllegalArgumentException("无法解码 " + file.getName());
        int width = bitmap.getWidth();
        int height = bitmap.getHeight();
        // Replicate the exact nearest sample locations of nativePrepareRgb from each source row.
        int[] row = new int[width];
        byte[] rgb = new byte[SwinlNpuEngine.PIXELS * 3];
        for (int y = 0; y < SwinlNpuEngine.HEIGHT; y++) {
            bitmap.getPixels(row, 0, width, 0, y * height / SwinlNpuEngine.HEIGHT, width, 1);
            for (int x = 0; x < SwinlNpuEngine.WIDTH; x++) {
                int pixel = row[x * width / SwinlNpuEngine.WIDTH];
                int offset = (y * SwinlNpuEngine.WIDTH + x) * 3;
                rgb[offset] = (byte) (pixel >> 16);
                rgb[offset + 1] = (byte) (pixel >> 8);
                rgb[offset + 2] = (byte) pixel;
            }
        }
        bitmap.recycle();
        engine.prepareRgb(rgb, SwinlNpuEngine.WIDTH * 3, 0, 0, SwinlNpuEngine.WIDTH, SwinlNpuEngine.HEIGHT);
        double prep = secondsSince(begin);
        engine.infer();
        return new JSONObject().put("name", file.getName()).put("prep_s", prep)
                .put("model_s", engine.modelNanos / 1e9).put("decode_s", engine.decodeNanos / 1e9)
                .put("cache_hits", engine.timings[3]).put("cold_compiles", engine.timings[4]);
    }

    private static double secondsSince(long time) {
        return (SystemClock.elapsedRealtimeNanos() - time) / 1e9;
    }
}
