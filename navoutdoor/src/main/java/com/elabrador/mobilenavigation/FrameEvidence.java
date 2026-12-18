package com.elabrador.mobilenavigation;

/** Immutable acquisition identity; reprojection must retain this object. */
final class FrameEvidence {
    static final long MAX_AGE_MILLIS = 1500;
    final NavigationRecording.CameraSegment recordingSegment;
    final String recordingSessionId;
    final String inferenceId = java.util.UUID.randomUUID().toString();
    final double cameraSeconds;
    final long generation;
    final long captureElapsedMillis;
    final long submittedElapsedMillis;
    final long cameraFrameNumber;
    final long captureNanos;

    FrameEvidence(double cameraSeconds, long generation, long nowWallMillis, long nowElapsedMillis) {
        this(cameraSeconds, generation, nowWallMillis, nowElapsedMillis, null);
    }

    FrameEvidence(double cameraSeconds, long generation, long nowWallMillis, long nowElapsedMillis,
                  NavigationRecording.CameraSegment segment) {
        this.cameraSeconds=cameraSeconds;
        this.generation=generation;
        recordingSegment = segment;
        recordingSessionId = segment == null ? null : segment.sessionId;
        submittedElapsedMillis=nowElapsedMillis;
        double age=nowWallMillis-cameraSeconds*1000.0;
        captureElapsedMillis=Double.isFinite(age) && age>=-100 && age<60000
                ? nowElapsedMillis-(long)Math.max(0,age) : -1;
        cameraFrameNumber = 0;
        captureNanos = 0;
    }
    FrameEvidence(double cameraSeconds, long generation, long captureElapsedMillis) {
        this(cameraSeconds, generation, captureElapsedMillis, null);
    }

    FrameEvidence(double cameraSeconds, long generation, long captureElapsedMillis,
                  NavigationRecording.CameraSegment segment) {
        this(cameraSeconds, generation, captureElapsedMillis, segment, 0, 0);
    }

    FrameEvidence(double cameraSeconds, long generation, long captureElapsedMillis,
                  NavigationRecording.CameraSegment segment, long cameraFrameNumber, long captureNanos) {
        this.cameraSeconds=cameraSeconds; this.generation=generation;
        this.captureElapsedMillis=captureElapsedMillis; this.submittedElapsedMillis=captureElapsedMillis;
        recordingSegment = segment;
        recordingSessionId = segment == null ? null : segment.sessionId;
        this.cameraFrameNumber = cameraFrameNumber;
        this.captureNanos = captureNanos;
    }
    long ageMillis(long now) { return captureElapsedMillis<0 ? Long.MAX_VALUE : now-captureElapsedMillis; }
    boolean fresh(long now) { long age=ageMillis(now); return age>=0 && age<MAX_AGE_MILLIS; }
}
