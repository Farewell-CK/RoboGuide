package com.seaway.guideassistant.naviindoor.core

/** Conservative fallback when Android's hardware step sensor supplies no events.
 * Requires two rise/fall cycles, not just a phone tilt or a single shake. */
class WalkingPulse {
    private var peakAt = -1L
    private var previousCycleAt = -1L
    private var lastAt = -1L
    fun reset() { peakAt = -1L; previousCycleAt = -1L; lastAt = -1L }
    fun observe(verticalAcceleration: Double, at: Long): Boolean {
        if (!verticalAcceleration.isFinite() || at <= lastAt) return false
        lastAt = at
        if (peakAt < 0 && verticalAcceleration >= 1.2) peakAt = at
        if (peakAt >= 0 && at - peakAt > 700) peakAt = -1
        if (peakAt < 0 || verticalAcceleration > -.5 || at - peakAt < 60) return false
        peakAt = -1
        val interval = if (previousCycleAt < 0) Long.MAX_VALUE else at - previousCycleAt
        if (interval < 300) return false
        previousCycleAt = at
        return interval in 300..1100
    }
}
