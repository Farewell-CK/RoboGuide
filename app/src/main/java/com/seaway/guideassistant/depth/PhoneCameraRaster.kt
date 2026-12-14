package com.seaway.guideassistant.depth

import com.elabrador.mobilenavigation.MonocularDepth
import java.nio.ByteBuffer

/** The same upright crop and pixel mapping for image sampling and intrinsics. */
internal class PhoneCameraRaster(
    private val rawWidth: Int,
    private val rawHeight: Int,
    private val clockwise: Boolean,
    private val sampleOffset: Float,
    private val cropTop: Int
) {
    private val cropHeight = rawWidth - cropTop
    private val pictureWidth = rawHeight * MonocularDepth.HEIGHT / cropHeight
    val scale = MonocularDepth.HEIGHT.toFloat() / cropHeight
    val imageLeft = (MonocularDepth.WIDTH - pictureWidth) / 2
    val imageRight = imageLeft + pictureWidth

    val sourceRows = IntArray(pictureWidth) { x ->
        val uprightX = ((x + sampleOffset) * rawHeight / pictureWidth).toInt()
        if (clockwise) rawHeight - 1 - uprightX else uprightX
    }

    val sourceCols = IntArray(MonocularDepth.HEIGHT) { y ->
        val uprightY = cropTop + ((y + sampleOffset) * cropHeight / MonocularDepth.HEIGHT).toInt()
        if (clockwise) uprightY else rawWidth - 1 - uprightY
    }

    fun decodeGray(luma: Plane, gray: ByteArray) {
        val pixels = luma.pixels
        val stride = luma.rowStride
        for (y in sourceCols.indices) {
            val column = sourceCols[y] * luma.pixelStride
            val target = y * MonocularDepth.WIDTH + imageLeft
            for (x in sourceRows.indices) {
                gray[target + x] = pixels[column + sourceRows[x] * stride]
            }
        }
    }

    fun decodeColors(luma: Plane, blue: Plane, red: Plane, gray: ByteArray?): IntArray {
        val colors = IntArray(MonocularDepth.WIDTH * MonocularDepth.HEIGHT)
        if (imageLeft > 0 || imageRight < MonocularDepth.WIDTH) colors.fill(0xff7b7468.toInt())
        val lumaPixels = luma.pixels
        val bluePixels = blue.pixels
        val redPixels = red.pixels
        val lumaStride = luma.rowStride
        val blueStride = blue.rowStride
        val redStride = red.rowStride
        for (y in sourceCols.indices) {
            val column = sourceCols[y]
            val lumaColumn = column * luma.pixelStride
            val blueColumn = column / 2 * blue.pixelStride
            val redColumn = column / 2 * red.pixelStride
            val target = y * MonocularDepth.WIDTH + imageLeft
            for (x in sourceRows.indices) {
                val row = sourceRows[x]
                val luminance = lumaPixels[lumaColumn + row * lumaStride]
                gray?.set(target + x, luminance)
                val level = ((luminance.toInt() and 255) - 16).coerceAtLeast(0) * 298
                val u = (bluePixels[blueColumn + row / 2 * blueStride].toInt() and 255) - 128
                val v = (redPixels[redColumn + row / 2 * redStride].toInt() and 255) - 128
                val r = ((level + 409 * v + 128) shr 8).coerceIn(0, 255)
                val g = ((level - 100 * u - 208 * v + 128) shr 8).coerceIn(0, 255)
                val b = ((level + 516 * u + 128) shr 8).coerceIn(0, 255)
                colors[target + x] = 0xff000000.toInt() or (r shl 16) or (g shl 8) or b
            }
        }
        return colors
    }

    /** Camera-thread scratch space. Preserve the buffer position for the video recorder. */
    class Plane {
        var pixels = ByteArray(0)
            private set
        var rowStride = 0
            private set
        var pixelStride = 0
            private set

        fun read(buffer: ByteBuffer, rowStride: Int, pixelStride: Int) {
            val input = buffer.duplicate()
            val length = input.remaining()
            if (pixels.size != length) pixels = ByteArray(length)
            input.get(pixels)
            this.rowStride = rowStride
            this.pixelStride = pixelStride
        }
    }

    fun principalX(rawCy: Float): Float {
        val uprightX = if (clockwise) rawHeight - 1 - rawCy else rawCy
        return imageLeft + resize(uprightX)
    }

    fun principalY(rawCx: Float): Float {
        val uprightY = if (clockwise) rawCx else rawWidth - 1 - rawCx
        return resize(uprightY - cropTop)
    }

    private fun resize(pixel: Float) = (pixel + sampleOffset) * scale - sampleOffset
}

/** Sample the two existing rasters directly from Camera2 without copying its full planes.
 * Slices are limited to the readable region. The recorder still owns the buffer positions.
 */
internal object PhoneRasterSampler {
    private val available = try {
        System.loadLibrary("swinl_plan")
        true
    } catch (_: UnsatisfiedLinkError) { false }

    fun decode(rgb: PhoneCameraRaster, tracking: PhoneCameraRaster,
               y: ByteBuffer, yRow: Int, yPixel: Int, u: ByteBuffer, uRow: Int, uPixel: Int,
               v: ByteBuffer, vRow: Int, vPixel: Int, gray: ByteArray): IntArray? {
        if (!available || !y.isDirect || !u.isDirect || !v.isDirect) return null
        val colors = IntArray(MonocularDepth.WIDTH * MonocularDepth.HEIGHT)
        if (rgb.imageLeft > 0 || rgb.imageRight < MonocularDepth.WIDTH) colors.fill(0xff7b7468.toInt())
        return colors.takeIf {
            sample(y.slice(), yRow, yPixel, u.slice(), uRow, uPixel, v.slice(), vRow, vPixel,
                rgb.sourceRows, rgb.sourceCols, rgb.imageLeft,
                tracking.sourceRows, tracking.sourceCols, tracking.imageLeft, colors, gray)
        }
    }

    private external fun sample(y: ByteBuffer, yRow: Int, yPixel: Int,
                                u: ByteBuffer, uRow: Int, uPixel: Int, v: ByteBuffer, vRow: Int, vPixel: Int,
                                rgbRows: IntArray, rgbCols: IntArray, rgbLeft: Int,
                                grayRows: IntArray, grayCols: IntArray, grayLeft: Int,
                                colors: IntArray, gray: ByteArray): Boolean
}
