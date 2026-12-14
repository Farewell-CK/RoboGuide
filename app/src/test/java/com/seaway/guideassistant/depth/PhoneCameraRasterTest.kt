package com.seaway.guideassistant.depth

import com.elabrador.mobilenavigation.MonocularDepth
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test
import java.nio.ByteBuffer

class PhoneCameraRasterTest {
    @Test
    fun bulkPlaneReadsPreservePositionAndSampleTheSamePaddedYuvPixels() {
        val raster = PhoneCameraRaster(8, 6, true, 0f, 0)
        val x = 173
        val y = 211
        val column = raster.sourceCols[y]
        val row = raster.sourceRows[x]
        val luma = plane(6, 8, 11, 1, row, column, 100)
        val blue = plane(3, 4, 10, 2, row / 2, column / 2, 150)
        val red = plane(3, 4, 9, 2, row / 2, column / 2, 110)
        val gray = ByteArray(MonocularDepth.WIDTH * MonocularDepth.HEIGHT) { 120.toByte() }
        val colors = raster.decodeColors(luma, blue, red, gray)
        val index = y * MonocularDepth.WIDTH + raster.imageLeft + x

        assertEquals(0xff45688e.toInt(), colors[index])
        assertEquals(100.toByte(), gray[index])
        assertEquals(120.toByte(), gray[y * MonocularDepth.WIDTH])
        val lumaOnly = ByteArray(gray.size) { 120.toByte() }
        raster.decodeGray(luma, lumaOnly)
        assertArrayEquals(gray, lumaOnly)
    }

    private fun plane(height: Int, width: Int, rowStride: Int, pixelStride: Int,
                      row: Int, column: Int, sample: Int): PhoneCameraRaster.Plane {
        val start = 3
        val length = (height - 1) * rowStride + (width - 1) * pixelStride + 1
        val buffer = ByteBuffer.allocateDirect(start + length)
        buffer.put(start + row * rowStride + column * pixelStride, sample.toByte())
        buffer.position(start)
        return PhoneCameraRaster.Plane().also {
            it.read(buffer, rowStride, pixelStride)
            assertEquals(start, buffer.position())
        }
    }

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
