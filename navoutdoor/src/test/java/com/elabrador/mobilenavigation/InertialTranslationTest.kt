package com.elabrador.mobilenavigation

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class InertialTranslationTest {
    @Test
    fun recoversTranslationWithOnlyTwelveGoodMatchesAndRejectsOutliers() {
        val matches = Array(20) { i ->
            val x = (i % 5 - 2) * 0.31
            val y = (i / 5 - 2) * 0.33
            val z = 2.1 + i % 3 * 0.5
            val rayX = if (i % 5 < 3) (x + 0.13) / (z + 0.25) else -0.34
            val rayY = if (i % 5 < 3) (y - 0.07) / (z + 0.25) else 0.45
            InertialTranslation.Match(x, y, z, rayX, rayY)
        }
        val fit = checkNotNull(InertialTranslation.fit(matches, 151.0, 151.0, 12))
        assertEquals(12, fit.inliers.size)
        assertEquals(0.13, fit.x, 1e-8)
        assertEquals(-0.07, fit.y, 1e-8)
        assertEquals(0.25, fit.z, 1e-8)
    }

    @Test
    fun rejectsMatchesWithoutSpatialSpread() {
        val matches = Array(20) { InertialTranslation.Match(0.0, 0.0, 2.0, 0.0, 0.0) }
        assertNull(InertialTranslation.fit(matches, 151.0, 151.0, 12))
    }
}
