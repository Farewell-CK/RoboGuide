package com.elabrador.mobilenavigation;

import java.util.Arrays;
import java.util.Random;
import java.util.concurrent.ThreadLocalRandom;

/**
 * Port of upstream Detector.get_road_plane / predict's confidence-only boost.
 */
final class SourceGroundConfidence {
    private static final int TRIALS = 20;
    private static final float MIN_DEPTH = 0.1f;
    private static final float FIT_MAX_DEPTH = 10f;
    private static final float INLIER_DISTANCE = 0.1f;
    private static final double MIN_NORMAL_LENGTH = 1e-4;
    private static final double MIN_WORLD_VERTICAL_COSINE = 0.71;

    static final class Result {
        final int boostedPoints;
        final int inliers;
        final boolean planeValid;
        final int candidatePoints;

        Result(int boostedPoints, int inliers, boolean planeValid, int candidatePoints) {
            this.boostedPoints = boostedPoints;
            this.inliers = inliers;
            this.planeValid = planeValid;
            this.candidatePoints = candidatePoints;
        }
    }

    private SourceGroundConfidence() {}

    static int[] walkableColors(int[] classColors) {
        return new int[] {
                SemanticPointCloud.sourceTreeColor(classColors[11]), // Pedestrian Area
                SemanticPointCloud.sourceTreeColor(classColors[15]), // Sidewalk
                SemanticPointCloud.sourceTreeColor(classColors[23])  // Lane Marking - Crosswalk
        };
    }

    /** The ground fit uses the depth raster before resampling it to the semantic mask. */
    static float[] depthFitPoints(float[] depth, int width, int height, float fx, float fy,
                                  float cx, float cy) {
        if (depth.length != width * height || !(fx > 0f) || !(fy > 0f)
                || !Float.isFinite(cx) || !Float.isFinite(cy)) return new float[0];
        float[] points = new float[depth.length * 3];
        int next = 0;
        for (int y = 0; y < height; y++) {
            float rayY = (y - cy) / fy;
            for (int x = 0; x < width; x++) {
                float meters = depth[y * width + x];
                if (!(meters > MIN_DEPTH && meters < FIT_MAX_DEPTH)) continue;
                points[next++] = (x - cx) / fx * meters;
                points[next++] = rayY * meters;
                points[next++] = meters;
            }
        }
        return next == points.length ? points : Arrays.copyOf(points, next);
    }

    static Result apply(SemanticPointCloud.Data cloud, float[] cameraToWorld,
                        int[] walkableTreeColors) {
        return apply(cloud, cameraToWorld, walkableTreeColors, ThreadLocalRandom.current());
    }

    static Result apply(SemanticPointCloud.Data cloud, float[] cameraToWorld,
                        int[] walkableTreeColors, float[] depthFitPoints) {
        return apply(cloud, cameraToWorld, walkableTreeColors, depthFitPoints,
                ThreadLocalRandom.current());
    }

    /** Injectable random source keeps tests independent of a lucky RANSAC draw. */
    static Result apply(SemanticPointCloud.Data cloud, float[] cameraToWorld,
                        int[] walkableTreeColors, Random random) {
        return apply(cloud, cameraToWorld, walkableTreeColors, null, random);
    }

    static Result apply(SemanticPointCloud.Data cloud, float[] cameraToWorld,
                        int[] walkableTreeColors, float[] depthFitPoints, Random random) {
        return apply(cloud, cameraToWorld, walkableTreeColors, depthFitPoints, random, false);
    }

    static Result applyPhone(SemanticPointCloud.Data cloud, float[] transform, int[] colors, float[] fit) {
        return apply(cloud, transform, colors, fit, ThreadLocalRandom.current(), true);
    }

    static Result apply(SemanticPointCloud.Data cloud, float[] cameraToWorld, int[] walkableTreeColors,
                        float[] depthFitPoints, Random random, boolean phone) {
        if (cloud == null || cloud.xyz == null || cloud.semanticRgb == null
                || cloud.confidence == null || cameraToWorld == null
                || cameraToWorld.length != 16 || walkableTreeColors == null || random == null
                || cloud.xyz.length % 3 != 0
                || cloud.xyz.length / 3 != cloud.semanticRgb.length
                || cloud.confidence.length != cloud.semanticRgb.length) {
            return new Result(0, 0, false, 0);
        }
        for (float value : cameraToWorld) {
            if (!Float.isFinite(value)) return new Result(0, 0, false, 0);
        }

        float[] fit = depthFitPoints == null ? cloud.xyz : depthFitPoints;
        return applyPlane(cloud, cameraToWorld, walkableTreeColors, fitPlane(fit, random, phone), phone);
    }

    // RANSAC needs only the captured depth raster. The vertical test and semantic
    // weighting must still use this frame's VINS pose and unmodified class mask.
    static final class Plane {
        final double x, y, z, offset;
        final int inliers, candidates;
        Plane(double x, double y, double z, double offset, int inliers, int candidates) {
            this.x=x; this.y=y; this.z=z; this.offset=offset;
            this.inliers=inliers; this.candidates=candidates;
        }
    }

    static Plane fitPlane(float[] fit, Random random, boolean phone) {
        int[] candidates = new int[fit.length / 3];
        int candidateCount = 0;
        for (int i = 0; i < candidates.length; i++) {
            int p = i * 3;
            if (validDepthPoint(fit, p) && fit[p + 2] < FIT_MAX_DEPTH) {
                candidates[candidateCount++] = p;
            }
        }
        if (candidateCount < 3) return new Plane(0, 0, 0, 0, 0, candidateCount);

        int bestInliers = 0;
        double bestX = 0, bestY = 0, bestZ = 0, bestOffset = 0;
        // The phone fit buffer is densely packed. Use exactly the same random triples,
        // Java normals and tie order, batching only the expensive distance counts.
        double[] planes = phone && candidateCount * 3 == fit.length ? new double[TRIALS * 4] : null;
        if (planes != null) Arrays.fill(planes, Double.NaN);
        for (int trial = 0; trial < TRIALS; trial++) {
            // np.random.choice(len(points), 3) samples with replacement by default.
            int a = candidates[random.nextInt(candidateCount)];
            int b = candidates[random.nextInt(candidateCount)];
            int c = candidates[random.nextInt(candidateCount)];
            double ux = fit[b] - fit[a];
            double uy = fit[b + 1] - fit[a + 1];
            double uz = fit[b + 2] - fit[a + 2];
            double vx = fit[c] - fit[a];
            double vy = fit[c + 1] - fit[a + 1];
            double vz = fit[c + 2] - fit[a + 2];
            double nx = uy * vz - uz * vy;
            double ny = uz * vx - ux * vz;
            double nz = ux * vy - uy * vx;
            double length = Math.sqrt(nx * nx + ny * ny + nz * nz);
            if (length < MIN_NORMAL_LENGTH) continue;
            nx /= length;
            ny /= length;
            nz /= length;
            double offset = -(nx * fit[a] + ny * fit[a + 1] + nz * fit[a + 2]);
            if (planes != null) {
                int j = trial * 4;
                planes[j] = nx;
                planes[j + 1] = ny;
                planes[j + 2] = nz;
                planes[j + 3] = offset;
                continue;
            }
            int inliers = 0;
            for (int i = 0; i < candidateCount; i++) {
                int p = candidates[i];
                if (Math.abs(nx * fit[p] + ny * fit[p + 1]
                        + nz * fit[p + 2] + offset) < INLIER_DISTANCE) inliers++;
            }
            // np.argmax retains the first winner when inlier counts tie.
            if (inliers > bestInliers) {
                bestInliers = inliers;
                bestX = nx;
                bestY = ny;
                bestZ = nz;
                bestOffset = offset;
            }
        }
        if (planes != null) {
            int[] counts = PhoneMapGeometry.countInliers(fit, planes, INLIER_DISTANCE);
            for (int i = 0; i < counts.length; i++) {
                if (counts[i] <= bestInliers) continue;
                bestInliers = counts[i];
                bestX = planes[4 * i];
                bestY = planes[4 * i + 1];
                bestZ = planes[4 * i + 2];
                bestOffset = planes[4 * i + 3];
            }
        }
        return new Plane(bestX, bestY, bestZ, bestOffset, bestInliers, candidateCount);
    }

    static Result applyPlane(SemanticPointCloud.Data cloud, float[] cameraToWorld,
                             int[] walkableTreeColors, Plane plane) {
        return applyPlane(cloud, cameraToWorld, walkableTreeColors, plane, false);
    }

    static Result applyPlane(SemanticPointCloud.Data cloud, float[] cameraToWorld,
                             int[] walkableTreeColors, Plane plane, boolean phone) {
        for (float value : cameraToWorld)
            if (!Float.isFinite(value)) return new Result(0, 0, false, 0);
        double bestX = plane.x, bestY = plane.y, bestZ = plane.z, bestOffset = plane.offset;
        int bestInliers = plane.inliers, candidateCount = plane.candidates;
        if (bestInliers == 0) return new Result(0, 0, false, candidateCount);

        // Upstream transforms normal and camera origin as points, then subtracts
        // them. Applying only the rotation avoids introducing translation error.
        double worldX = cameraToWorld[0] * bestX + cameraToWorld[1] * bestY
                + cameraToWorld[2] * bestZ;
        double worldY = cameraToWorld[4] * bestX + cameraToWorld[5] * bestY
                + cameraToWorld[6] * bestZ;
        double worldZ = cameraToWorld[8] * bestX + cameraToWorld[9] * bestY
                + cameraToWorld[10] * bestZ;
        double worldLength = Math.sqrt(worldX * worldX + worldY * worldY + worldZ * worldZ);
        if (!(worldLength > 0) || Math.abs(worldZ / worldLength) < MIN_WORLD_VERTICAL_COSINE) {
            return new Result(0, bestInliers, false, candidateCount);
        }

        if (phone) {
            int count = PhoneMapGeometry.weightFloor(cloud.xyz, cloud.semanticRgb, cloud.confidence,
                    walkableTreeColors, bestX, bestY, bestZ, bestOffset, INLIER_DISTANCE);
            if (count >= 0) return new Result(count, bestInliers, true, candidateCount);
        }
        int boosted = 0;
        for (int i = 0; i < cloud.semanticRgb.length; i++) {
            int p = i * 3;
            // The source uses depth < 10 only for fitting. Its resulting mask
            // covers every valid depth pixel, including those farther than 10 m.
            if (!validDepthPoint(cloud.xyz, p)
                    || Math.abs(bestX * cloud.xyz[p] + bestY * cloud.xyz[p + 1]
                    + bestZ * cloud.xyz[p + 2] + bestOffset) >= INLIER_DISTANCE
                    || !contains(walkableTreeColors, cloud.semanticRgb[i])) continue;
            cloud.confidence[i] *= 10f;
            boosted++;
        }
        return new Result(boosted, bestInliers, true, candidateCount);
    }

    private static boolean validDepthPoint(float[] xyz, int offset) {
        return Float.isFinite(xyz[offset]) && Float.isFinite(xyz[offset + 1])
                && Float.isFinite(xyz[offset + 2]) && xyz[offset + 2] > MIN_DEPTH;
    }

    private static boolean contains(int[] colors, int color) {
        for (int candidate : colors) if (candidate == color) return true;
        return false;
    }
}
