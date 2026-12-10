package com.seaway.guideassistant.depth

import com.elabrador.mobilenavigation.MonocularDepth
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class GlassesDepthProjectionTest {
    private val width = MonocularDepth.WIDTH
    private val height = MonocularDepth.HEIGHT
    private val focal = 330.51f

    @Test
    fun projectsOnlyObservedCellsInFront() {
        val depth = FloatArray(width * height) { Float.NaN }
        for (row in 120 until 236) {
            for (column in 200..240) depth[row * width + column] = 1.05f
        }
        val grid = GlassesDepthProjection.project(depth, focal)
        assertNotNull(grid)
        grid!!
        assertEquals(80, grid.size)
        assertTrue(grid[50][39] > 0)
        assertTrue(grid[50][40] > 0)
        assertTrue(grid.indices.filter { it != 50 }.all { row -> grid[row].all { it == -1 } })
        assertEquals(-1, grid[50][10])
    }

    @Test
    fun ignoresInvalidDepthAndIsolatedPixels() {
        val depth = FloatArray(width * height) { 8.0f }
        depth[141 * width + 224] = 1.05f
        assertNull(GlassesDepthProjection.project(depth, focal))
        assertNull(GlassesDepthProjection.project(depth, Float.NaN))
        assertNull(GlassesDepthProjection.project(floatArrayOf(1.05f), focal))
    }

    @Test
    fun phonePreviewShowsMeasuredDepthBeyondFourMeters() {
        val depth = FloatArray(width * height) { Float.NaN }
        for (row in 120 until 236) {
            for (column in 200..240) depth[row * width + column] = 5.55f
        }
        val grid = checkNotNull(GlassesDepthProjection.project(depth, focal, centerX = 224f))
        assertEquals(80, grid.size)
        assertTrue(grid[77][40] > 0)
        assertEquals(-1, grid[60][40])
        assertNull(GlassesDepthProjection.project(depth, focal))
    }

    @Test
    fun previewRetainsLastGridAcrossLateAndUnprojectableFrames() {
        val capturedAt = 10_000L
        assertEquals(GlassesDepthProjection.PreviewState.LIVE,
            GlassesDepthProjection.previewState(capturedAt, 11_480L, latestFrameProjected = true))
        assertEquals(GlassesDepthProjection.PreviewState.UPDATING,
            GlassesDepthProjection.previewState(capturedAt, 11_541L, latestFrameProjected = true))
        assertEquals(GlassesDepthProjection.PreviewState.UPDATING,
            GlassesDepthProjection.previewState(capturedAt, 11_200L, latestFrameProjected = false))
        assertEquals(GlassesDepthProjection.PreviewState.LIVE,
            GlassesDepthProjection.previewState(11_000L, 11_541L, latestFrameProjected = true))
    }

    @Test
    fun previewWaitsWhenNoGridIsAvailableOrTheHeldGridExpires() {
        assertEquals(GlassesDepthProjection.PreviewState.WAITING,
            GlassesDepthProjection.previewState(-1L, 11_000L, latestFrameProjected = false))
        assertEquals(GlassesDepthProjection.PreviewState.WAITING,
            GlassesDepthProjection.previewState(10_000L, 13_000L, latestFrameProjected = false))
    }
}
