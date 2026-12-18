package com.elabrador.mobilenavigation

/** Camera-to-map transform in the coordinate system of the first valid RGB/depth pair. */
class GlassesPose internal constructor(
    @get:JvmName("getGeneration") internal val generation: Long,
    internal val rotation: DoubleArray,
    internal val position: DoubleArray,
    val inliers: Int
) {
    internal companion object {
        fun origin(generation: Long) = GlassesPose(
            generation, doubleArrayOf(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
            DoubleArray(3), 0
        )
    }
}
