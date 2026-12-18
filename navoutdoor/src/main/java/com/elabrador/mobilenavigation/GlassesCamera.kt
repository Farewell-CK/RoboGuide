package com.elabrador.mobilenavigation

import com.intel.realsense.librealsense.DistortionType
import com.intel.realsense.librealsense.Intrinsic
import kotlin.math.roundToInt

/** G11M Pro calibration for the full 4:3 RTSP picture resized for Metric3D. */
object GlassesCamera {
    const val VIDEO_WIDTH = 1632
    const val VIDEO_HEIGHT = 1224
    const val FOCAL_PX = 1203.9993f
    private const val SCALE = MonocularDepth.WIDTH.toDouble() / VIDEO_WIDTH
    private const val centerX = (810.568131 + 0.5) * SCALE - 0.5
    private const val centerY = (592.586198 + 0.5) * SCALE - 0.5

    internal val distortion = doubleArrayOf(0.148139838, -0.399527158, -0.001161725, 0.000368323, 0.355934898)

    internal fun cameraMatrix(focalPx: Float) = doubleArrayOf(
        focalPx.toDouble(), 0.0, centerX,
        0.0, focalPx * (1206.002103 / 1203.999289), centerY,
        0.0, 0.0, 1.0
    )

    @JvmName("semanticCloud")
    internal fun semanticCloud(
        depth: FloatArray, focalPx: Float, mask: IntArray, confidence: FloatArray,
        maskWidth: Int, maskHeight: Int, colors: IntArray, focalY: Float, cx: Float, cy: Float
    ): SemanticPointCloud.Data {
        val width = MonocularDepth.WIDTH
        val height = MonocularDepth.HEIGHT
        val phoneIntrinsics = cx.isFinite() && cy.isFinite() && focalY.isFinite()
        val maxRange = if (phoneIntrinsics) 10f else 6f
        val depthZ16 = ByteArray(depth.size * 2)
        for (index in depth.indices) {
            val meters = depth[index]
            if (meters !in 0.25f..maxRange) continue
            val millimeters = (meters * 1000f).roundToInt()
            depthZ16[index * 2] = millimeters.toByte()
            depthZ16[index * 2 + 1] = (millimeters ushr 8).toByte()
        }
        val intrinsics = cameraMatrix(focalPx)
        val camera = if (phoneIntrinsics) {
            Intrinsic(width, height, cx, cy, focalPx, focalY, DistortionType.NONE.value(), FloatArray(5))
        } else Intrinsic(width, height, intrinsics[2].toFloat(), intrinsics[5].toFloat(),
            intrinsics[0].toFloat(), intrinsics[4].toFloat(), DistortionType.BROWN_CONRADY.value(),
            FloatArray(distortion.size) { distortion[it].toFloat() })
        return SemanticPointCloud.generate(mask, confidence, maskWidth, maskHeight,
            depthZ16, width, height, width * 2, 0.001f, camera, 0, 0, width, height, colors)
    }

    fun horizontalRay(column: Int, row: Int, inputFocalPx: Float): Double {
        val distortedX = (column - centerX) / inputFocalPx
        val distortedY = (row - centerY) / (inputFocalPx * (1206.002103 / 1203.999289))
        var x = distortedX
        var y = distortedY
        // Invert the calibrated Brown–Conrady distortion at this pixel.
        repeat(5) {
            val r2 = x * x + y * y
            val radial = 1.0 + r2 * (0.148139838 + r2 * (-0.399527158 + r2 * 0.355934898))
            val xy = x * y
            val tangentialX = 2.0 * -0.001161725 * xy + 0.000368323 * (r2 + 2.0 * x * x)
            val tangentialY = -0.001161725 * (r2 + 2.0 * y * y) + 2.0 * 0.000368323 * xy
            x = (distortedX - tangentialX) / radial
            y = (distortedY - tangentialY) / radial
        }
        return x
    }
}
