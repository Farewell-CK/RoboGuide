package com.seaway.guideassistant.depth

import org.junit.Assert.*
import org.junit.Test

class PhoneViewQualityTest {
    @Test fun onlySustainedBlackActivePixelsTriggerAndLightRestoresImmediately() {
        val q = PhoneViewQuality()
        val rgb = IntArray(448 * 336) { if (it % 448 in 56 until 392) 0xff010101.toInt() else -1 }
        fun sample(at: Long) = q.sample(rgb, 56, 392, 448, at)
        for (i in 0L..700L step 100L) sample(i)
        assertFalse(q.dark)
        sample(800L)
        assertTrue(q.dark)
        rgb.fill(0xff666666.toInt())
        sample(900L)
        assertFalse(q.dark)
    }

    @Test fun gapsAndCameraChangesCannotCountAsDarkTime() {
        val q = PhoneViewQuality()
        val frame = IntArray(448 * 336)
        for (at in listOf(0L, 2000L, 2400L)) q.sample(frame, 0, 448, 448, at)
        assertFalse(q.dark)
        q.reset()
        q.sample(frame, 0, 448, 448, 2800L)
        assertFalse(q.dark)
    }
}
