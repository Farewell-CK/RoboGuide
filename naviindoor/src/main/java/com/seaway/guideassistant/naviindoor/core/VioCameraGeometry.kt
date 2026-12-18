package com.seaway.guideassistant.naviindoor.core

import kotlin.math.*

/** Pixel-center mapping shared by luma resampling and the pinhole camera passed to VINS. */
class VioCameraGeometry(val rawWidth: Int, val rawHeight: Int, val rotation: Int,
                        val left: Int, val top: Int, val right: Int, val bottom: Int,
                        rawFx: Double, rawFy: Double, rawCx: Double, rawCy: Double,
                        distortion: List<Double> = emptyList(), skew: Double = 0.0) {
    val height = 336
    val stride = 448
    val width: Int
    val imageLeft: Int
    val fx: Float
    val fy: Float
    val cx: Float
    val cy: Float
    val sourceX: IntArray
    val sourceY: IntArray

    init {
        require(rotation == 90 || rotation == 270) { "当前手机相机方向暂不支持移动定位" }
        require(left >= 0 && top >= 0 && right <= rawWidth && bottom <= rawHeight && right > left && bottom > top)
        require(rawFx > 0 && rawFy > 0 && listOf(rawFx, rawFy, rawCx, rawCy, skew).all { it.isFinite() })
        require(distortion.isEmpty() || distortion.size == 5 && distortion.all { it.isFinite() })
        val cropWidth = right - left
        val cropHeight = bottom - top
        width = (cropHeight * height / cropWidth).coerceAtLeast(1)
        require(width <= stride)
        imageLeft = (stride - width) / 2
        val sx = width.toDouble() / cropHeight
        val sy = height.toDouble() / cropWidth
        fx = (rawFy * sx).toFloat()
        fy = (rawFx * sy).toFloat()
        val uprightCx = if (rotation == 90) cropHeight - 1 - (rawCy - top) else rawCy - top
        val uprightCy = if (rotation == 90) rawCx - left else cropWidth - 1 - (rawCx - left)
        cx = (imageLeft + (uprightCx + .5) * sx - .5).toFloat()
        cy = ((uprightCy + .5) * sy - .5).toFloat()
        sourceX = IntArray(width * height)
        sourceY = IntArray(width * height)
        for (y in 0 until height) for (x in 0 until width) {
            val ux = (x + .5) / sx - .5
            val uy = (y + .5) / sy - .5
            var rx = left + if (rotation == 90) uy else cropWidth - 1 - uy
            var ry = top + if (rotation == 90) cropHeight - 1 - ux else ux
            if (distortion.isNotEmpty()) {
                val ny = (ry - rawCy) / rawFy
                val nx = (rx - rawCx - skew * ny) / rawFx
                val r2 = nx * nx + ny * ny
                val radial = 1 + distortion[0] * r2 + distortion[1] * r2 * r2 + distortion[2] * r2 * r2 * r2
                val xd = nx * radial + 2 * distortion[3] * nx * ny + distortion[4] * (r2 + 2 * nx * nx)
                val yd = ny * radial + distortion[3] * (r2 + 2 * ny * ny) + 2 * distortion[4] * nx * ny
                rx = rawFx * xd + skew * yd + rawCx
                ry = rawFy * yd + rawCy
            }
            val i = y * width + x
            sourceX[i] = rx.roundToInt().takeIf { it in 0 until rawWidth } ?: -1
            sourceY[i] = ry.roundToInt().takeIf { it in 0 until rawHeight } ?: -1
        }
    }
}
