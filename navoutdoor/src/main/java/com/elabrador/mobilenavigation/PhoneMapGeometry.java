package com.elabrador.mobilenavigation;

import java.util.Arrays;

/** Pinhole-only phone path. Keep the Z16 cloud and the full float ground-fit raster distinct. */
final class PhoneMapGeometry {
    static { System.loadLibrary("swinl_plan"); }

    final SemanticPointCloud.Data cloud;
    final float[] fitPoints;

    private PhoneMapGeometry(SemanticPointCloud.Data cloud, float[] fitPoints) {
        this.cloud = cloud;
        this.fitPoints = fitPoints;
    }

    static PhoneMapGeometry build(float[] depth, float fx, float fy, float cx, float cy,
                                  int[] mask, float[] confidence, int width, int height, int[] colors) {
        return build(depth, fx, fy, cx, cy, mask, confidence, width, height, colors, true);
    }

    static PhoneMapGeometry build(float[] depth, float fx, float fy, float cx, float cy,
                                  int[] mask, float[] confidence, int width, int height, int[] colors,
                                  boolean needFitPoints) {
        int size = Math.multiplyExact(width, height);
        if (width <= 0 || height <= 0 || size > 1_000_000 || depth.length != MonocularDepth.WIDTH * MonocularDepth.HEIGHT
                || mask.length < size || confidence.length < size || !(fx > 0f && fy > 0f)
                || !Float.isFinite(fx) || !Float.isFinite(fy) || !Float.isFinite(cx) || !Float.isFinite(cy))
            throw new IllegalArgumentException("Invalid phone projection inputs");
        float[] xyz = new float[size * 3], conf = new float[size];
        float[] fit = needFitPoints ? new float[depth.length * 3] : null;
        int[] rgb = new int[size], palette = new int[colors.length];
        for (int i = 0; i < colors.length; i++) palette[i] = SemanticPointCloud.sourceTreeColor(colors[i]);
        long packed = project(depth, MonocularDepth.WIDTH, MonocularDepth.HEIGHT, fx, fy, cx, cy,
                mask, confidence, width, height, palette, xyz, rgb, conf, fit);
        int count = (int)packed, fitSize = (int)(packed >>> 32);
        if (count != size) {
            xyz = Arrays.copyOf(xyz, count * 3);
            rgb = Arrays.copyOf(rgb, count);
            conf = Arrays.copyOf(conf, count);
        }
        return new PhoneMapGeometry(new SemanticPointCloud.Data(xyz, rgb, conf),
                fit == null || fitSize == fit.length ? fit : Arrays.copyOf(fit, fitSize));
    }

    private static native long project(float[] depth, int dw, int dh, float fx, float fy, float cx, float cy,
                                       int[] mask, float[] confidence, int width, int height, int[] palette,
                                       float[] xyz, int[] rgb, float[] conf, float[] fit);

    static native boolean renderDepth(float[] raw, float scale, int[] colors, float[] metric);
    static native int weightFloor(float[] xyz, int[] labels, float[] confidence, int[] walkable,
                                  double nx, double ny, double nz, double offset, double threshold);
    static native int[] countInliers(float[] fit, double[] planes, double threshold);
}
