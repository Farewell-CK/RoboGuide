package com.elabrador.mobilenavigation

import com.elabrador.mobilenavigation.GlassesObstacleGuidance.Cue
import com.elabrador.mobilenavigation.GlassesObstacleGuidance.Observation
import org.junit.Assert.assertEquals
import org.junit.Test

class GlassesObstacleGuidanceTest {
    private val now = 4000L

    private fun cue(front: Float, left: Float = 2f, right: Float = 2f, age: Long = 400L) =
        GlassesObstacleGuidance.evaluate(Observation(left, front, right, now - age), now, 0.65f, 1.2f)

    @Test
    fun phoneDoesNotUseOldDepthAfterTiltingAtTheSameYaw() {
        val original = floatArrayOf(1f, 0f, 0f, 0f, 1f, 0f, 0f, 0f, 1f)
        val degrees = Math.toRadians(20.0)
        val c = kotlin.math.cos(degrees).toFloat()
        val s = kotlin.math.sin(degrees).toFloat()
        val tilted = floatArrayOf(1f, 0f, 0f, 0f, c, -s, 0f, s, c)
        val guidance = GlassesNavigationGuidance(0.65f, 1.2f).apply {
            phoneCamera = true
        }
        guidance.observeDepth(100,
            GlassesObstacleGuidance.Observation(2f, 2f, 2f, 100, 0f, original))
        guidance.observeViewDirection(0f, original)
        assertEquals(GlassesObstacleGuidance.Cue.NONE, guidance.previewCue(120))
        guidance.observeViewDirection(0f, tilted)
        assertEquals(GlassesObstacleGuidance.Cue.UNAVAILABLE, guidance.previewCue(130))
        guidance.observeDepth(150,
            GlassesObstacleGuidance.Observation(2f, 0.6f, 2f, 150, 0f, tilted))
        assertEquals(GlassesObstacleGuidance.Cue.STOP, guidance.previewCue(170))
    }

    @Test
    fun phoneRejectsDepthFromBeforeATurn() {
        val guidance = GlassesNavigationGuidance(0.65f, 1.2f).apply {
            phoneCamera = true
        }
        guidance.observeDepth(100, GlassesObstacleGuidance.Observation(2f, 2f, 2f, 100, 176f))
        guidance.observeViewDirection(-178f)
        assertEquals(GlassesObstacleGuidance.Cue.NONE, guidance.previewCue(120))
        guidance.observeViewDirection(-150f)
        assertEquals(GlassesObstacleGuidance.Cue.UNAVAILABLE, guidance.previewCue(150))
        guidance.observeDepth(160, GlassesObstacleGuidance.Observation(2f, 0.6f, 2f, 160, -149f))
        assertEquals(GlassesObstacleGuidance.Cue.STOP, guidance.previewCue(170))
    }

    @Test
    fun narrowFrontObstacleNeedsConsistentNearbyPixels() {
        val width = MonocularDepth.WIDTH
        val height = MonocularDepth.HEIGHT
        val depths = FloatArray(width * height) { 2f }
        val x = width / 2
        val y = height / 2
        depths[y * width + x] = 0.55f
        assertEquals(true, narrowFrontObstacle(depths, width, height, 1f).isNaN())
        for (row in y - 8..y + 8) {
            for (column in x - 8..x + 8) depths[row * width + column] = 0.58f
        }
        assertEquals(0.58f, narrowFrontObstacle(depths, width, height, 1f), 0.001f)
    }

    @Test fun stopsForInvalidOrExpiredFrontEvidence() {
        assertEquals(Cue.UNAVAILABLE, GlassesObstacleGuidance.evaluate(null, now, 0.65f, 1.2f))
        assertEquals(Cue.UNAVAILABLE, cue(Float.NaN))
        assertEquals(Cue.UNAVAILABLE, cue(0f))
        assertEquals(Cue.UNAVAILABLE, cue(0.4f, age = 1500L))
        assertEquals(Cue.UNAVAILABLE, cue(2f, age = -1L))
    }

    @Test fun prioritizesFrontalStopAndWarnings() {
        assertEquals(Cue.STOP, cue(0.65f, left = 0.5f, right = 0.5f))
        assertEquals(Cue.FRONT, cue(1.2f, left = 0.5f))
    }

    @Test fun reportsSidesWithoutIssuingMovementInstructions() {
        assertEquals(Cue.LEFT, cue(2f, left = 0.8f))
        assertEquals(Cue.RIGHT, cue(2f, left = Float.NaN, right = 0.8f))
        assertEquals(Cue.BOTH_SIDES, cue(2f, left = 0.8f, right = 0.8f))
        assertEquals(Cue.NONE, cue(2f))
    }
}
