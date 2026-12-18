package com.seaway.guideassistant.depth

import org.junit.Assert.assertEquals
import org.junit.Test

class PhoneCameraRasterTest {
    @Test
    fun cropSelectsBottomOfUprightImageWithEitherSensorOrientation() {
        val clockwise = PhoneCameraRaster(1080, 1080, true, 0.5f, 270)
        val counterclockwise = PhoneCameraRaster(1080, 1080, false, 0.5f, 270)

        assertEquals(0, clockwise.imageLeft)
        assertEquals(448, clockwise.imageRight)
        assertEquals(271, clockwise.sourceCols.first())
        assertEquals(1078, clockwise.sourceCols.last())
        assertEquals(808, counterclockwise.sourceCols.first())
        assertEquals(1, counterclockwise.sourceCols.last())
        assertEquals(1078, clockwise.sourceRows.first())
        assertEquals(1, clockwise.sourceRows.last())
    }

    @Test
    fun modelCropAndFullVinsImageProjectTheSameRayToDifferentPixels() {
        val square = PhoneCameraRaster(1080, 1080, true, 0.5f, 0)
        val crop = PhoneCameraRaster(1080, 1080, true, 0.5f, 270)
        val rawCenter = 539.5f
        val rawFocal = 646.361f

        assertEquals(56, square.imageLeft)
        assertEquals(392, square.imageRight)
        assertEquals(167.5f, square.principalY(rawCenter), 0.001f)
        assertEquals(223.5f, crop.principalX(rawCenter), 0.001f)
        assertEquals(111.5f, crop.principalY(rawCenter), 0.001f)
        assertEquals(268.12f, rawFocal * crop.scale, 0.01f)

        val rawX = 750f
        val rawY = 470f
        val squareRayX = (square.principalX(rawY) - square.principalX(rawCenter)) / (rawFocal * square.scale)
        val cropRayX = (crop.principalX(rawY) - crop.principalX(rawCenter)) / (rawFocal * crop.scale)
        val squareRayY = (square.principalY(rawX) - square.principalY(rawCenter)) / (rawFocal * square.scale)
        val cropRayY = (crop.principalY(rawX) - crop.principalY(rawCenter)) / (rawFocal * crop.scale)
        assertEquals(squareRayX, cropRayX, 0.000001f)
        assertEquals(squareRayY, cropRayY, 0.000001f)
    }
}
