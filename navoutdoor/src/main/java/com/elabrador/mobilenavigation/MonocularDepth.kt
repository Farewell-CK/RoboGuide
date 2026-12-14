package com.elabrador.mobilenavigation

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import android.graphics.Bitmap
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import java.security.MessageDigest
import kotlin.math.abs
import kotlin.math.roundToInt

private fun floatBuffer(size: Int): FloatBuffer = ByteBuffer.allocateDirect(size * Float.SIZE_BYTES)
    .order(ByteOrder.nativeOrder()).asFloatBuffer()

/** Metric3D ViT-Small with a MediaTek FP16 trunk and ONNX Runtime CPU upsampling. */
class MonocularDepth @JvmOverloads constructor(
    trunk: File, tail: File, cacheDirectory: File, private val calibratePhoneDepth: Boolean = true
) : AutoCloseable {
    companion object {
        const val WIDTH = 448
        const val HEIGHT = 336
        private const val PIXELS = WIDTH * HEIGHT
        private const val CANONICAL_FX = 1000f
        private const val OPTIMIZED_TAIL_SHA256 = "54001eb8830a7a6165f1d526d3d8bdb437815971767143e6c445de1ea4305214"
        private const val WEIGHTS = "/depth_model/decoder/update_block_11/Mul_output_0"
        private const val FIELD = "/depth_model/decoder/Sub_8_output_0"
        private val weightShape = longArrayOf(1, 144, 84, 112)
        private val fieldShape = longArrayOf(1, 6, 84, 112)
        private val depthShape = longArrayOf(1, HEIGHT.toLong(), WIDTH.toLong())

        init { System.loadLibrary("swinl_plan") }

    }

    /** Prepared on the capture thread and loaned to one inference at a time. */
    class Input {
        private val pixels = IntArray(PIXELS)
        internal val tensor = floatBuffer(3 * PIXELS)

        fun prepare(bitmap: Bitmap) {
            require(bitmap.width == WIDTH && bitmap.height == HEIGHT)
            bitmap.getPixels(pixels, 0, WIDTH, 0, 0, WIDTH, HEIGHT)
            tensor.clear()
            for (pixel in pixels) tensor.put((pixel ushr 16 and 255).toFloat())
            for (pixel in pixels) tensor.put((pixel ushr 8 and 255).toFloat())
            for (pixel in pixels) tensor.put((pixel and 255).toFloat())
            tensor.flip()
        }

        fun copyRgb(): ByteArray {
            val rgb = ByteArray(pixels.size * 3)
            var index = 0
            for (pixel in pixels) {
                rgb[index++] = (pixel ushr 16).toByte()
                rgb[index++] = (pixel ushr 8).toByte()
                rgb[index++] = pixel.toByte()
            }
            return rgb
        }

        fun copyArgb(): IntArray = pixels.copyOf()
    }

    data class Result(
        val preview: Bitmap,
        val sectorsMeters: FloatArray?,
        val metricDepth: FloatArray?
    )

    private val nativeTail = tail.length() in 1L..32_768L && MessageDigest.getInstance("SHA-256")
        .digest(tail.readBytes()).joinToString("") { "%02x".format(it) } == OPTIMIZED_TAIL_SHA256
    private val environment = if (nativeTail) null else OrtEnvironment.getEnvironment()
    private val session = environment?.let { ort -> OrtSession.SessionOptions().use { options ->
        options.setIntraOpNumThreads(4)
        options.setInterOpNumThreads(1)
        ort.createSession(tail.absolutePath, options)
    } }
    private var plan = try {
        createPlan(trunk.absolutePath, cacheDirectory.absolutePath)
    } catch (error: Throwable) {
        session?.close()
        throw error
    }
    private val weights = floatBuffer(144 * 84 * 112)
    private val field = floatBuffer(6 * 84 * 112)
    private val previewColors = IntArray(PIXELS)
    private val depths = FloatArray(PIXELS)

    fun estimate(input: Input, inputFocalPx: Float?, includeMetricDepth: Boolean = false): Result {
        runPlan(plan, input.tensor, weights, field)
        return finishDepth(inputFocalPx, includeMetricDepth, false)
    }

    fun estimatePhone(argb: IntArray, focalPx: Float, includeMetricDepth: Boolean,
                      pictureLeft: Int, pictureRight: Int): Result {
        runArgbPlan(plan, argb, weights, field)
        return finishDepth(focalPx, includeMetricDepth, true, pictureLeft, pictureRight)
    }

    private fun finishDepth(inputFocalPx: Float?, includeMetricDepth: Boolean,
                            findNarrowFrontObstacle: Boolean, pictureLeft: Int = 0, pictureRight: Int = WIDTH): Result {
        if (nativeTail) upsampleDepth(weights, field, depths) else runOnnxTail()
        if (pictureLeft > 0 || pictureRight < WIDTH) {
            for (row in 0 until HEIGHT) {
                val start = row * WIDTH
                depths.fill(Float.NaN, start, start + pictureLeft)
                depths.fill(Float.NaN, start + pictureRight, start + WIDTH)
            }
        }
        val scale = inputFocalPx?.div(CANONICAL_FX)
        val applyPhoneCalibration = findNarrowFrontObstacle && calibratePhoneDepth && nativeTail
        val sectors = scale?.let { factor ->
            val front = sectorDistance(36, 64, factor, pictureLeft, pictureRight)
            val patch = if (findNarrowFrontObstacle) narrowFrontObstacle(depths, WIDTH, HEIGHT, factor,
                pictureLeft, pictureRight) else Float.NaN
            val distances = floatArrayOf(sectorDistance(5, 33, factor, pictureLeft, pictureRight),
                if (patch.isFinite() && (!front.isFinite() || patch < front)) patch else front,
                sectorDistance(67, 95, factor, pictureLeft, pictureRight))
            // Keep the raw sample validity gate and close-obstacle thresholds.
            if (applyPhoneCalibration) {
                for (index in distances.indices) distances[index] = calibratePhoneDistance(distances[index])
            }
            distances
        }
        val maxDepth = when {
            scale == null -> 12f
            applyPhoneCalibration -> 6f
            else -> 4f
        }
        val metricDepth = if (includeMetricDepth && scale != null) FloatArray(PIXELS) else null
        // Only the bundled phone tail uses the 6 m colour scale and this calibration.
        // Sector and independent stop distances have already been calculated above.
        if (applyPhoneCalibration && scale != null &&
            PhoneMapGeometry.renderDepth(depths, scale, previewColors, metricDepth)) {
            return Result(Bitmap.createBitmap(previewColors, WIDTH, HEIGHT, Bitmap.Config.ARGB_8888),
                sectors, metricDepth)
        }
        for (i in depths.indices) {
            val raw = depths[i] * (scale ?: 1f)
            val value = if (applyPhoneCalibration) calibratePhoneDistance(raw) else raw
            if (!value.isFinite() || value <= 0f) {
                previewColors[i] = 0xff000000.toInt()
                metricDepth?.set(i, Float.NaN)
                continue
            }
            metricDepth?.set(i, value)
            val far = (value / maxDepth).coerceIn(0f, 1f)
            val red = (255 * (1 - far)).roundToInt()
            val green = (225 * (1 - abs(2 * far - 1))).roundToInt()
            val blue = (255 * far).roundToInt()
            previewColors[i] = 0xff000000.toInt() or (red shl 16) or (green shl 8) or blue
        }
        return Result(Bitmap.createBitmap(previewColors, WIDTH, HEIGHT, Bitmap.Config.ARGB_8888),
            sectors, metricDepth)
    }

    private fun runOnnxTail() {
        val ort = checkNotNull(environment)
        val tail = checkNotNull(session)
        OnnxTensor.createTensor(ort, weights, weightShape).use { weightTensor ->
            OnnxTensor.createTensor(ort, field, fieldShape).use { fieldTensor ->
                tail.run(mapOf(WEIGHTS to weightTensor, FIELD to fieldTensor), setOf("predicted_depth")).use { result ->
                    val output = result.get("predicted_depth").orElseThrow() as OnnxTensor
                    require(output.info.shape.contentEquals(depthShape)) {
                        "Metric3D depth output must be ${WIDTH}×${HEIGHT}"
                    }
                    output.floatBuffer.get(depths)
                }
            }
        }
    }

    private fun sectorDistance(left: Int, right: Int, scale: Float, pictureLeft: Int, pictureRight: Int): Float {
        // Match the existing D455f sector bounds, valid range and 20th percentile.
        val samples = FloatArray(PIXELS / 64)
        var count = 0
        val pictureWidth = pictureRight - pictureLeft
        for (y in HEIGHT * 35 / 100 until HEIGHT * 82 / 100 step 8) {
            for (x in pictureLeft + pictureWidth * left / 100 until pictureLeft + pictureWidth * right / 100 step 8) {
                val meters = depths[y * WIDTH + x] * scale
                if (meters in 0.25f..6f) samples[count++] = meters
            }
        }
        if (count < 8) return Float.NaN
        samples.sort(0, count)
        return samples[((count - 1) * 0.20f).roundToInt()]
    }

    override fun close() {
        if (plan == 0L) return
        closePlan(plan)
        plan = 0
        session?.close()
    }

    private external fun createPlan(path: String, cache: String): Long
    private external fun runPlan(handle: Long, input: FloatBuffer, weights: FloatBuffer, field: FloatBuffer)
    private external fun runArgbPlan(handle: Long, argb: IntArray, weights: FloatBuffer, field: FloatBuffer)
    private external fun upsampleDepth(weights: FloatBuffer, field: FloatBuffer, output: FloatArray)
    private external fun closePlan(handle: Long)
}
