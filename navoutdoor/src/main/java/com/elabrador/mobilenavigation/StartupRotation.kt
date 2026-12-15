package com.elabrador.mobilenavigation

/** UI diagnostic only, never used to accept or reject a VINS measurement. */
internal class StartupRotation {
    private var start = -1L
    private var last = -1L
    private var radians = 0.0
    @Volatile private var rapidAt = -1L

    fun sample(time: Long, x: Float, y: Float, z: Float) {
        val dt = time - last
        last = time
        if (start < 0L || dt !in 1..100_000_000L) {
            start = time
            radians = 0.0
            rapidAt = -1L
            return
        }
        radians += kotlin.math.sqrt((x*x + y*y + z*z).toDouble()) * dt / 1e9
        val duration = time - start
        if (duration >= 600_000_000L) {
            if (Math.toDegrees(radians) * 1e9 / duration >= 60.0) rapidAt = time / 1_000_000L
            start = time
            radians = 0.0
        }
    }

    fun rapid(now: Long): Boolean {
        val at = rapidAt
        return at >= 0L && now - at in 0L..1200L
    }
}
