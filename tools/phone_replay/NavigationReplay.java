package com.elabrador.mobilenavigation;

import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import java.io.File;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.HashMap;
import java.util.Map;
import java.util.Random;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.CompletableFuture;
import org.json.JSONArray;
import org.json.JSONObject;

public final class NavigationReplay {
    private static final int W = 448, H = 336, SW = 384, SH = 288, SP = SW * SH;
    private static boolean exportLeaves;
    private static final class Frame {
        final String id;
        final float fx, fy, cx, cy;
        final float[] pose, projection;
        final int[] argb = new int[W * H];
        final byte[] rgb = new byte[W * H * 3];
        final byte[] labels;
        final float[] confidence, depth;
        Frame(File folder, JSONObject info) throws Exception {
            id = info.getString("frame");
            fx = (float)info.getDouble("fx_px"); fy = (float)info.getDouble("fy_px");
            cx = (float)info.getDouble("cx_px"); cy = (float)info.getDouble("cy_px");
            pose = matrix(info.getJSONArray("pose"));
            projection = matrix(info.getJSONArray("projection"));
            Bitmap image = BitmapFactory.decodeFile(new File(folder, id + ".png").getPath());
            if (image == null || image.getWidth() != W || image.getHeight() != H) throw new IllegalArgumentException(id);
            image.getPixels(argb, 0, W, 0, 0, W, H);
            image.recycle();
            byte[] packed = SemanticSegmenter.packPhoneRgb(argb);
            System.arraycopy(packed, 0, rgb, 0, rgb.length);
            labels = exportLeaves ? null : bytes(folder, id + ".labels");
            confidence = exportLeaves ? null : floats(bytes(folder, id + ".confidence"));
            depth = floats(bytes(folder, id + ".depth"));
        }
    }

    private static byte[] bytes(File folder, String path) throws Exception {
        return Files.readAllBytes(new File(folder, path).toPath());
    }
    private static JSONArray readLabels(File folder, String path) throws Exception {
        return new JSONObject(new String(bytes(folder, path), java.nio.charset.StandardCharsets.UTF_8))
                .getJSONArray("labels");
    }
    private static float[] floats(byte[] values) {
        float[] result = new float[values.length / 4];
        ByteBuffer.wrap(values).order(ByteOrder.LITTLE_ENDIAN).asFloatBuffer().get(result);
        return result;
    }
    private static float[] matrix(JSONArray data) throws Exception {
        float[] result = new float[data.length()];
        for (int i = 0; i < result.length; i++) result[i] = (float)data.getDouble(i);
        return result;
    }
    private static int color(JSONObject entry) throws Exception {
        JSONArray color = entry.getJSONArray("color");
        return color.getInt(0) << 16 | color.getInt(1) << 8 | color.getInt(2);
    }
    private static int diff(float[] a, float[] b) {
        if (a.length != b.length) throw new IllegalStateException("Different lengths");
        int n = 0;
        for (int i = 0; i < a.length; i++) if (Float.floatToRawIntBits(a[i]) != Float.floatToRawIntBits(b[i])) n++;
        return n;
    }
    private static int diff(int[] a, int[] b) {
        if (a.length != b.length) throw new IllegalStateException("Different lengths");
        int n = 0;
        for (int i = 0; i < a.length; i++) if (a[i] != b[i]) n++;
        return n;
    }
    private static long differenceNanos(long start) { return System.nanoTime() - start; }

    private static final class Result {
        int[] labels, grid, display;
        float[] depth, conf, leaves;
        long semanticNs, depthNs, pairedNs, mapNs;
    }
    private static float[] depth(Frame frame, MonocularDepth model, Result result) {
        long start = System.nanoTime();
        MonocularDepth.Result estimate = model.estimatePhone(frame.argb, frame.fx, true, 0, W);
        result.depthNs = differenceNanos(start);
        estimate.getPreview().recycle();
        return estimate.getMetricDepth();
    }

    private static boolean overlap = true;
    private static final ExecutorService geometry=Executors.newSingleThreadExecutor();

    private static Result run(Frame frame, SwinlNpuEngine swin, MonocularDepth metric,
                              ExecutorService worker, long tree, int[] colors,
                              Map<Integer, Float> costs, int seed) throws Exception {
        Result result = new Result();
        long started = System.nanoTime();
        CompletableFuture<float[]> pending = new CompletableFuture<>();
        CompletableFuture<SourceGroundConfidence.Plane> fit = !overlap ? CompletableFuture.completedFuture(null) : pending.thenApplyAsync(depth -> {
            float[] points=SourceGroundConfidence.depthFitPoints(depth, W, H, frame.fx, frame.fy, frame.cx, frame.cy);
            return SourceGroundConfidence.fitPlane(points, new Random(seed), true);
        }, geometry);
        worker.execute(() -> {
            try { pending.complete(depth(frame,metric,result)); }
            catch(Throwable error) { pending.completeExceptionally(error); }
        });
        swin.prepareRgb(frame.rgb, W * 3, 0, 0, W, H);
        swin.infer();
        result.semanticNs = swin.modelNanos;
        result.depth = pending.get().clone();
        result.pairedNs = differenceNanos(started);
        result.labels = new int[SP];
        NavigationSemanticLabels.toMapillary(swin.mask, result.labels);
        result.conf = swin.confidence.clone();
        long mappingStart = System.nanoTime();
        SourceGroundConfidence.Plane ready=SemanticSegmenter.completedPlane(fit);
        PhoneMapGeometry g=PhoneMapGeometry.build(result.depth,frame.fx,frame.fy,frame.cx,frame.cy,result.labels,result.conf,SW,SH,colors,ready==null);
        SemanticPointCloud.Data cloud=g.cloud;
        if (ready!=null) SourceGroundConfidence.applyPlane(cloud,frame.pose,SourceGroundConfidence.walkableColors(colors),ready,true);
        else SourceGroundConfidence.apply(cloud,frame.pose,SourceGroundConfidence.walkableColors(colors),g.fitPoints,new Random(seed),true);
        if (exportLeaves && cloud.confidence.length == 0) return result;
        if (NativeOctomap.nativeInsert(tree, cloud.xyz, cloud.semanticRgb, cloud.confidence, frame.pose) <= 0)
            throw new IllegalStateException("Empty tree at frame " + frame.id);
        float[] projection = frame.projection;
        float yaw = (float)Math.atan2(projection[4], projection[0]);
        float[] snapshot = NativeOctomap.nativeExportLeafs(tree);
        if (exportLeaves) result.leaves = snapshot;
        MapTransform.Grid grid = MapTransform.sourcePlanningGrid(snapshot,
                projection[3], projection[7], projection[11], projection[3], projection[7], yaw, costs, true);
        result.grid = grid.cost;
        result.display = grid.displayCost;
        result.mapNs = differenceNanos(mappingStart);
        return result;
    }

    public static void main(String[] args) throws Exception {
        File folder = new File(args[0]);
        JSONArray mapColors = readLabels(folder, "colors.json");
        int[] colors = new int[65];
        for (int i = 0; i < colors.length; i++) colors[i] = color(mapColors.getJSONObject(i));
        JSONArray mapCosts = readLabels(folder, "costs.json");
        Map<Integer, Float> costs = new HashMap<>();
        for (int i = 0; i < mapCosts.length(); i++) {
            JSONObject row = mapCosts.getJSONObject(i);
            costs.put(color(row), (float)row.getDouble("degree"));
        }
        JSONArray frames = new JSONArray(new String(bytes(folder, "frames.json"),
                java.nio.charset.StandardCharsets.UTF_8));
        if(frames.length()==0) throw new IllegalArgumentException("No matched frames");
        int rounds=Integer.parseInt(args[6]);
        exportLeaves = args.length >= 8 && args[7].equals("temporal");
        if (exportLeaves && rounds != 1) throw new IllegalArgumentException("One temporal run per export");
        long tree = NativeOctomap.nativeCreate(0.2f);
        ExecutorService worker = Executors.newSingleThreadExecutor();
        try (MonocularDepth metric = new MonocularDepth(new File(args[3]), new File(args[4]), new File(args[5]))) {
            try (SwinlNpuEngine swin=createSwin(args[1],args[2],true)){
             run(new Frame(folder,frames.getJSONObject(0)),swin,metric,worker,tree,colors,costs,42);

             if (exportLeaves) System.out.println("frame,leaf_count,gridHash");
             else System.out.println("mode,round,elapsed_ms,rss_kib,frame,semantic_ns,depth_ns,pair_ns,map_ns,labels_diff,conf_diff,depth_diff,gridHash");
             long start=System.nanoTime();
             for (int round=0; round<rounds; round++) {
              NativeOctomap.nativeClear(tree);
              for(int i=0;i<frames.length();i++){
              if (exportLeaves && frames.getJSONObject(i).getBoolean("reset")) NativeOctomap.nativeClear(tree);
              Frame frame=new Frame(folder,frames.getJSONObject(i));
              overlap = args.length<8 || !args[7].equals("ab") || ((round+i)%2==0);
              Result r=run(frame,swin,metric,worker,tree,colors,costs,1200+i);
              if (exportLeaves) {
                  if (diff(r.depth,frame.depth)!=0) throw new IllegalStateException("Depth changed " + frame.id);
                  if (r.leaves == null) {
                      System.out.println(frame.id+",0,");
                      continue;
                  }
                  ByteBuffer out = ByteBuffer.allocate(4*r.leaves.length).order(ByteOrder.LITTLE_ENDIAN);
                  out.asFloatBuffer().put(r.leaves);
                  Files.write(new File(folder,frame.id+".leaves").toPath(),out.array());
                  System.out.println(frame.id+","+r.leaves.length/8+","+Arrays.hashCode(r.grid));
                  continue;
              }
              int diffLabels=0;for(int j=0;j<SP;j++)if((frame.labels[j]&255)!=r.labels[j])diffLabels++;
              String mem=Files.readAllLines(new File("/proc/self/status").toPath()).stream()
                      .filter(line -> line.startsWith("VmRSS:")).findFirst().orElseThrow(IllegalStateException::new).replaceAll("[^0-9]","");
              System.out.println((overlap?"overlap":"serial")+","+round+","+(System.nanoTime()-start)/1000000+","+mem+","+frame.id+","+r.semanticNs+","+r.depthNs+","+r.pairedNs+","+r.mapNs+","+diffLabels+","+diff(r.conf,frame.confidence)+","+diff(r.depth,frame.depth)+","+Arrays.hashCode(r.grid));
             }
             }
            }
        }finally{geometry.shutdown();worker.shutdown();NativeOctomap.nativeDestroy(tree);}
    }
    private static SwinlNpuEngine createSwin(String plan, String cache, boolean reuse) throws Exception {
        java.lang.reflect.Constructor<SwinlNpuEngine> constructor =
                SwinlNpuEngine.class.getDeclaredConstructor(String.class, String.class, boolean.class);
        constructor.setAccessible(true);
        return constructor.newInstance(plan, cache, reuse);
    }
}
