package com.elabrador.mobilenavigation

/**
 * Piecewise metric correction for the bundled 448 × 336 Metric3D model.
 * The near field stays on the original scale through the 1.2 m obstacle warning.
 * The intermediate slopes approximate the reference depths in the D455f replay.
 */
internal fun calibratePhoneDistance(meters: Float): Float = when {
    !meters.isFinite() || meters <= 1.2f -> meters
    meters <= 1.6f -> 1.2f + (meters - 1.2f) * 1.5f
    meters <= 4f -> 1.8f + (meters - 1.6f) * 2.05f
    else -> 6.72f + (meters - 4f) * 1.35f
}
