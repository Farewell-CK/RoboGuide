package com.seaway.guideassistant.fragment

/**
 * Only a fresh guidance callback may confirm a movement. Never replay on a timer.
 * null leaves the reader alone. The screen keeps the full, current angle.
 */
internal class PhoneRouteSpeech {
    private var candidate = ""
    private var since = 0L
    private var lastSeen = -1L
    private var spoken = ""
    private var moving = false
    private var waiting = false
    private var dangerActive = false

    fun reset() {
        candidate = ""
        lastSeen = -1L
        spoken = ""
        moving = false
        waiting = false
        dangerActive = false
    }

    fun update(text: String, danger: Boolean, ready: Boolean, now: Long): String? {
        val previous = lastSeen
        lastSeen = now
        if (danger || text.startsWith("停止") || text.startsWith("请停下")) {
            dangerActive = true
            candidate = ""
            moving = false
            waiting = true
            return sayOnce(text.ifBlank { "停止" })
        }
        if (dangerActive) {
            // A cleared depth latch must not suppress the next independent stop.
            dangerActive = false
            spoken = ""
        }
        if (text.isBlank()) {
            val hadRoute = candidate.isNotEmpty() || moving
            candidate = ""
            moving = false
            // Never interrupt depth-stop speech with a transient empty route.
            if (waiting || (!hadRoute && !ready)) return null
            waiting = true
            return sayOnce(REPLAN)
        }
        val action = when {
            text == "直走" -> text
            text.startsWith("原地向后转") -> "原地向后转"
            text.startsWith("原地左转") -> "原地左转"
            text.startsWith("原地右转") -> "原地右转"
            text.startsWith("左转") -> "左转"
            text.startsWith("右转") -> "右转"
            else -> text
        }
        if (action != candidate || now - previous !in 0L..MAX_SAMPLE_GAP) {
            candidate = action
            since = now
            if (!moving) return null
            moving = false
            waiting = true
            return sayOnce("停止")
        }
        if (now - since < CONFIRM_MS || moving) return null
        waiting = false
        moving = true
        return sayOnce(action)
    }

    private fun sayOnce(message: String): String? {
        if (spoken == message) return null
        spoken = message
        return message
    }

    companion object {
        const val REPLAN = "停止，正在重新规划"
        const val CONFIRM_MS = 450L
        const val MAX_SAMPLE_GAP = 300L
    }
}
