package com.elabrador.mobilenavigation

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class PhoneDepthCalibrationTest {
    @Test
    fun preservesNearWarningsAndInvalidSamples() {
        for (distance in listOf(0.24f, 0.25f, 0.65f, 1.15f, 1.2f)) {
            assertEquals(distance, calibratePhoneDistance(distance), 0f)
        }
        assertTrue(calibratePhoneDistance(Float.NaN).isNaN())
        assertEquals(Float.POSITIVE_INFINITY, calibratePhoneDistance(Float.POSITIVE_INFINITY), 0f)
    }

    @Test
    fun expandsMidRangeWithoutReorderingDepth() {
        assertEquals(2.62f, calibratePhoneDistance(2f), 0.001f)
        assertEquals(4.67f, calibratePhoneDistance(3f), 0.001f)
        val values = (25..800).map { calibratePhoneDistance(it / 100f) }
        assertTrue(values.zipWithNext().all { (near, far) -> near < far })
    }
}
