package com.seaway.guideassistant.depth

import com.elabrador.mobilenavigation.MonocularDepth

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
