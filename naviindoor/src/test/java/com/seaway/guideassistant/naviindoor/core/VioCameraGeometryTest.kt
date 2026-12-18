package com.seaway.guideassistant.naviindoor.core

import org.junit.Assert.*
import org.junit.Test

class VioCameraGeometryTest {
    private fun geometry(rotation: Int = 90, left: Int = 0, top: Int = 0, right: Int = 640, bottom: Int = 480) =
        VioCameraGeometry(640, 480, rotation, left, top, right, bottom, 500.0, 500.0, 319.5, 239.5)

    @Test fun rotatedCameraAndLumaHaveTheSamePrincipalPoint() {
        for (rotation in listOf(90, 270)) {
            val g = geometry(rotation)
            assertEquals(252, g.width)
            assertEquals(98, g.imageLeft)
            assertEquals(223.5f, g.cx, .001f)
            assertEquals(167.5f, g.cy, .001f)
            assertEquals(262.5f, g.fx, .001f)
        }
    }
    @Test fun oppositeSensorOrientationsReverseTheSameSamplingGrid() {
        val a = geometry(90); val b = geometry(270)
        val i = 11 * a.width + 21 // Avoid the exact half-pixel tie of nearest-neighbor sampling.
        assertEquals(639, a.sourceX[i] + b.sourceX[i])
        assertEquals(479, a.sourceY[i] + b.sourceY[i])
    }
    @Test fun viewportCropChangesSamplingAndIntrinsicsTogether() {
        val g = geometry(left = 80, top = 60, right = 560, bottom = 420)
        assertEquals(223.5f, g.cx, .001f)
        assertEquals(167.5f, g.cy, .001f)
        assertEquals(350f, g.fx, .001f)
        assertTrue(g.sourceX.all { it in 80 until 560 })
        assertTrue(g.sourceY.all { it in 60 until 420 })
    }
    @Test fun asymmetricPrincipalPointIsRotatedInsteadOfAssumedCentered() {
        val a = VioCameraGeometry(640, 480, 90, 0, 0, 640, 480, 500.0, 600.0, 300.0, 210.0)
        val b = VioCameraGeometry(640, 480, 270, 0, 0, 640, 480, 500.0, 600.0, 300.0, 210.0)
        assertEquals(447f, a.cx + b.cx, .001f)
        assertEquals(335f, a.cy + b.cy, .001f)
        assertEquals(315f, a.fx, .001f)
        assertEquals(262.5f, a.fy, .001f)
    }
    @Test(expected = IllegalArgumentException::class) fun rejectsUnsupportedOrientationRatherThanUsingWrongImuAxes() {
        geometry(rotation = 0)
    }
}
