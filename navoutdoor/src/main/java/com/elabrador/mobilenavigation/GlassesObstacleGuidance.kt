package com.elabrador.mobilenavigation

/** Cues from the glasses depth sectors. All distances are in meters. */
internal object GlassesObstacleGuidance {
    const val MAX_AGE_MILLIS = 1500L

    enum class Cue(val text: String, val level: GuidanceLevel) {
        UNAVAILABLE("请停下，眼镜深度暂不可用", GuidanceLevel.DANGER),
        STOP("请停下，前方有近障", GuidanceLevel.DANGER),
        FRONT("前方有障碍，请小心", GuidanceLevel.WARNING),
        BOTH_SIDES("左右两侧有障碍，请小心", GuidanceLevel.WARNING),
        LEFT("左侧有障碍，请小心", GuidanceLevel.WARNING),
        RIGHT("右侧有障碍，请小心", GuidanceLevel.WARNING),
        NONE("", GuidanceLevel.MUTED)
    }

    data class Observation(val left: Float, val front: Float, val right: Float, val capturedAt: Long,
                           val viewDirection: Float = Float.NaN,
                           val cameraToInertial: FloatArray? = null)

    private val minRotationTrace = 1.0 + 2.0 * kotlin.math.cos(Math.toRadians(12.0))

    fun matchesView(observation: Observation?, currentDirection: Float,
                    currentAttitude: FloatArray? = null): Boolean {
        if (observation == null) return false
        val fromAttitude = observation.cameraToInertial
        if (fromAttitude != null || currentAttitude != null) {
            if (fromAttitude?.size != 9 || currentAttitude?.size != 9) return false
            // For camera-to-inertial rotations, trace(R_oldᵀ R_now) = 1 + 2 cos(angle).
            val trace = fromAttitude.indices.sumOf { fromAttitude[it].toDouble() * currentAttitude[it] }
            return trace >= minRotationTrace
        }
        val from = observation.viewDirection
        if (!from.isFinite() || !currentDirection.isFinite()) return false
        val change = DynamicHeadingCalibrator.normalizeDegrees((currentDirection - from).toDouble())
        return kotlin.math.abs(change) <= 12.0
    }

    enum class UnavailableReason { NO_OBSERVATION, EXPIRED, INVALID_FRONT }

    fun unavailableReason(observation: Observation?, now: Long): UnavailableReason? = when {
        observation == null -> UnavailableReason.NO_OBSERVATION
        now - observation.capturedAt !in 0 until MAX_AGE_MILLIS -> UnavailableReason.EXPIRED
        !observation.front.isFinite() || observation.front <= 0f -> UnavailableReason.INVALID_FRONT
        else -> null
    }

    fun evaluate(observation: Observation?, now: Long, stopMeters: Float, warningMeters: Float): Cue {
        if (observation == null || unavailableReason(observation, now) != null) return Cue.UNAVAILABLE
        if (observation.front <= stopMeters) return Cue.STOP
        if (observation.front <= warningMeters) return Cue.FRONT
        val left = observation.left > 0f && observation.left <= warningMeters
        val right = observation.right > 0f && observation.right <= warningMeters
        return when {
            left && right -> Cue.BOTH_SIDES
            left -> Cue.LEFT
            right -> Cue.RIGHT
            else -> Cue.NONE
        }
    }
}
