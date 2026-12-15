package com.seaway.guideassistant.depth

/** Observe only the active RGB raster. Padding in the VINS canvas must not count. */
internal class PhoneViewQuality {
    private var darkSince = -1L
    private var sampledAt = -1L
    var dark = false
        private set

    fun reset() {
        dark = false
        darkSince = -1L
        sampledAt = -1L
    }

    fun sample(pixels: IntArray, left: Int, right: Int, width: Int, now: Long) {
        if (sampledAt >= 0 && now - sampledAt in 0L until 100L) return
        if (sampledAt >= 0 && now - sampledAt !in 0L..500L) reset()
        sampledAt = now
        var lit = 0
        var count = 0
        for (y in 0 until pixels.size / width step 12) {
            for (x in left until right step 12) {
                val rgb = pixels[y * width + x]
                if ((rgb and 0xff) > 12 || (rgb shr 8 and 0xff) > 12 || (rgb shr 16 and 0xff) > 12) lit++
                count++
            }
        }
        if (count == 0 || lit * 100 >= count) darkSince = -1L
        else if (darkSince < 0L) darkSince = now
        dark = darkSince >= 0L && now - darkSince >= 800L
    }
}
