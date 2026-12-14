package com.elabrador.mobilenavigation;

/** Android VINS estimator built from the phone port's C++ sources. */
final class PhoneVinsEstimator {
    static { System.loadLibrary("vins_phone_estimator"); }
    private PhoneVinsEstimator() {}

    static native long nativeCreate(int width, int height, double focalLength,
                                    double accNoise, double gyroNoise,
                                    double accRandomWalk, double gyroRandomWalk,
                                    double gravity, double solverTime, int iterations,
                                    double keyframeParallax, boolean estimateTimeOffset,
                                    double timeOffset, int extrinsicMode,
                                    double[] imuFromCameraRotation,
                                    double[] imuFromCameraTranslation);
    static native void nativeDestroy(long handle);
    static native void nativeReset(long handle);
    static native boolean nativeProcess(long handle, double imageTimestampSeconds,
                                        double[] imu, double[] features);
    static native double nativeCurrentTimeOffset(long handle);
    static native double[] nativeLatestPose(long handle);
}
