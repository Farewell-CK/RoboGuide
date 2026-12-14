package com.elabrador.mobilenavigation

/** RGB, depth and pose from a single monocular observation. */
class GlassesNavigationFrame(
    val capturedAt: Long, val heading: Float, val focalPx: Float?, val sectors: FloatArray?,
    val rgb: ByteArray?, val depth: FloatArray?, val pose: GlassesPose? = null,
    val centerX: Float = Float.NaN, val centerY: Float = Float.NaN,
    val focalY: Float = Float.NaN,
    val phoneVins: PhoneVisualInertialTracker? = null,
    val vinsGeneration: Long = 0L,
    val recordingSegment: NavigationRecording.CameraSegment? = null,
    val cameraFrameNumber: Long = 0L,
    val captureNanos: Long = 0L,
    // PhoneCameraRaster allocates a fresh, immutable ARGB raster for every exposure.
    val phoneArgb: IntArray? = null
)
