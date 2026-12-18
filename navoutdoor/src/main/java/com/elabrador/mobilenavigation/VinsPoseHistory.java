package com.elabrador.mobilenavigation;

import java.util.ArrayDeque;
import java.util.Deque;

/** Short TF-style pose buffer used to align delayed semantic output to its camera frame. */
final class VinsPoseHistory {
    private static final int MAX_POSES = 600;
    private final Deque<VinsMono.Pose> poses = new ArrayDeque<>();
    private final double maxHistorySeconds;
    private final double maxInterpolationGapSeconds;

    VinsPoseHistory() {
        this(30.0, 0.20);
    }

    VinsPoseHistory(double maxHistorySeconds, double maxInterpolationGapSeconds) {
        this.maxHistorySeconds = maxHistorySeconds;
        this.maxInterpolationGapSeconds = maxInterpolationGapSeconds;
    }

    synchronized void add(VinsMono.Pose pose) {
        if (pose == null || !pose.initialized) return;
        VinsMono.Pose last = poses.peekLast();
        if (last != null && pose.timestamp < last.timestamp) return;
        if (last != null && pose.timestamp == last.timestamp) poses.removeLast();
        poses.addLast(pose);
        while (poses.size() > MAX_POSES
                || (poses.size() > 1
                && pose.timestamp - poses.peekFirst().timestamp > maxHistorySeconds)) {
            poses.removeFirst();
        }
    }

    synchronized VinsMono.Pose at(double timestamp) {
        if (poses.isEmpty() || timestamp < poses.peekFirst().timestamp
                || timestamp > poses.peekLast().timestamp) return null;
        VinsMono.Pose before = null;
        for (VinsMono.Pose pose : poses) {
            if (pose.timestamp == timestamp) return pose;
            if (pose.timestamp > timestamp) {
                if (before == null || pose.timestamp - before.timestamp > maxInterpolationGapSeconds) return null;
                return VinsMono.Pose.interpolate(before, pose, timestamp);
            }
            before = pose;
        }
        return null;
    }

    synchronized VinsMono.Pose atOrNearest(double timestamp, double maxDeltaSeconds) {
        if (poses.isEmpty() || !Double.isFinite(timestamp) || maxDeltaSeconds < 0.0) return null;
        VinsMono.Pose first = poses.peekFirst();
        VinsMono.Pose last = poses.peekLast();
        if (timestamp < first.timestamp) {
            return first.timestamp - timestamp <= maxDeltaSeconds ? first : null;
        }
        if (timestamp > last.timestamp) {
            return timestamp - last.timestamp <= maxDeltaSeconds ? last : null;
        }
        VinsMono.Pose interpolated = at(timestamp);
        if (interpolated != null) return interpolated;

        // A frame near a measured pose can use it without interpolating across an outage.
        // Keep the measured timestamp so that freshness checks still apply.
        VinsMono.Pose closest = null;
        double delta = maxDeltaSeconds;
        for (VinsMono.Pose pose : poses) {
            double offset = Math.abs(pose.timestamp - timestamp);
            if (offset <= delta) {
                closest = pose;
                delta = offset;
            }
            if (pose.timestamp > timestamp) break;
        }
        return closest;
    }

    synchronized void clear() {
        poses.clear();
    }
}
