package com.elabrador.mobilenavigation

/** The sector percentile can miss thin obstacles. Require a local cluster of near pixels. */
internal fun narrowFrontObstacle(depths: FloatArray, width: Int, height: Int, scale: Float,
                                 pictureLeft: Int = 0, pictureRight: Int = width): Float {
    val pictureWidth = pictureRight - pictureLeft
    val patch = FloatArray(9)
    var nearest = Float.POSITIVE_INFINITY
    for (y in height * 35 / 100 + 4 until height * 82 / 100 - 4 step 4) {
        for (x in pictureLeft + pictureWidth * 36 / 100 + 4 until pictureLeft + pictureWidth * 64 / 100 - 4 step 4) {
            val center = depths[y * width + x] * scale
            if (center !in 0.10f..0.90f) continue
            var count = 0
            for (dy in -4..4 step 4) for (dx in -4..4 step 4) {
                val meters = depths[(y + dy) * width + x + dx] * scale
                if (meters in 0.10f..0.90f) patch[count++] = meters
            }
            if (count >= 7) {
                patch.sort(0, count)
                nearest = minOf(nearest, patch[6])
            }
        }
    }
    return nearest.takeIf { it.isFinite() } ?: Float.NaN
}
