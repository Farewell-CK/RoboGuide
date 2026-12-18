package com.seaway.guideassistant.naviindoor.core

/** Cues are short navigation instructions; obstacle speech keeps priority in the runtime. */
class NavigationAnnouncementPolicy {
    private var last = ""
    private var lastAt = -1L
    fun reset() { last = ""; lastAt = -1 }
    fun shouldSpeak(text: String, at: Long): Boolean {
        if (text.isBlank() || at < lastAt) return false
        val interval = when (text) {
            "到达目的地" -> Long.MAX_VALUE
            "直行" -> 30_000L
            "前方左转", "前方右转", "前方到达目的地" -> 15_000L
            else -> 10_000L
        }
        if (text == last && at - lastAt < interval) return false
        last = text; lastAt = at
        return true
    }
}
