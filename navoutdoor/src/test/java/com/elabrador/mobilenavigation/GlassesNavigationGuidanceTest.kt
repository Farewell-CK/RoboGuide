package com.elabrador.mobilenavigation

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.cos
import kotlin.math.sin

class GlassesNavigationGuidanceTest {
    private val guidance = GlassesNavigationGuidance(0.65f, 1.2f)
    private val path = listOf(floatArrayOf(0f, 0f), floatArrayOf(0f, 2f))
    private val straight = LocalPlanner.PathResult(path, true, 0f, false, 0, 0, 0)
    private val right = LocalPlanner.PathResult(path, true, -40f, false, 0, 0, 1)
    private val origin = GlassesPose.origin(7L)

    @Test
    fun delayedSemanticsCanGuideAfterTurnOnlyWhenProjectedAtNewPose() {
        val capture = observe(0)
        val turned = observe(600, pose = turn())
        assertFalse(guidance.accept(projection(capture, capture), 800))
        assertTrue(guidance.accept(projection(capture, turned), 800))
        assertEquals("直走", guidance.update(800, 0f).text)
    }

    @Test
    fun closeDepthStopsAnAcceptedMapAndRecoveryRequiresFreshFrames() {
        val capture = observe(0)
        assertTrue(guidance.accept(projection(capture, capture), 25))
        assertEquals("直走", guidance.update(25, 0f).text)
        observe(100, front = 0.58f)
        assertEquals("请停下，前方有近障", guidance.update(150, 0f).text)
        for (time in 600L..2400L step 600L) {
            val view = observe(time)
            assertTrue(guidance.accept(projection(capture, view), time))
            guidance.update(time, 0f)
        }
        assertEquals("直走", guidance.update(2400, 0f).text)
    }

    @Test
    fun missingTrackingAndExpiredDepthStopEvenWhenSemanticIsFresh() {
        val capture = observe(0)
        assertTrue(guidance.accept(projection(capture, capture), 25))
        assertEquals("直走", guidance.update(25, 0f).text)
        observe(600, pose = null)
        assertEquals("请停下，正在恢复眼镜定位", guidance.update(600, 0f).text)
        assertFalse(guidance.accept(projection(capture, capture), 700))
        assertEquals("请停下，眼镜深度暂不可用", guidance.update(2100, 0f).text)
    }

    @Test
    fun holdingTheOldMapDuringALongGapKeepsOccupancyAndRemovesTheOldPath() {
        val capture = observe(0)
        val occupancy = arrayOf(intArrayOf(-1, 90, 0))
        val overlay = LocalPlanner.PathResult.waitingWithGrid("", arrayOf(intArrayOf(127, 90, 0)))
        val update = GlassesSemanticMap.Projection(overlay, capture.evidence, capture, 0f, occupancy)
        assertTrue(guidance.accept(update, 20))
        observe(5_500, pose = null)

        val held = guidance.retainedMap(5_520)!!
        assertTrue(held.visualizationGrid.contentDeepEquals(occupancy))
        assertFalse(held.planned)
        val recovered = observe(6_000)
        assertTrue(guidance.accept(projection(capture, recovered), 6_100))
        assertEquals(null, guidance.retainedMap(6_100))
    }

    @Test
    fun newNearObstacleInTheChosenDirectionStopsTheDetour() {
        val capture = observe(0)
        assertTrue(guidance.accept(projection(capture, capture, right), 25))
        assertEquals(GuidanceLevel.WARNING, guidance.update(25, 0f).level)
        observe(600, right = 0.52f)
        assertEquals("停止", guidance.update(650, 0f).text)
    }

    @Test
    fun freshDepthAndReprojectionDoNotExtendSemanticCaptureWindow() {
        val capture = observe(0)
        for (time in 600L..9600L step 600L) {
            val projected = observe(time)
            assertTrue(guidance.accept(projection(capture, projected), time))
            assertEquals("直走", guidance.update(time, 0f).text)
        }
        val expired = observe(10_000)
        assertFalse(guidance.accept(projection(capture, expired), 10_000))
        assertEquals("停止", guidance.update(10_000, 0f).text)
    }

    @Test
    fun oldProjectionCannotGuideAfterTrackerOriginChanges() {
        val capture = observe(0)
        observe(600, pose = GlassesPose.origin(8L))
        assertFalse(guidance.accept(projection(capture, capture), 650))
    }

    @Test
    fun rebuiltMapWaitsForHeadingAlignmentWithFreshDepth() {
        val old = observe(0)
        assertTrue(guidance.accept(projection(old, old), 20))
        val rebuilt = observe(8_500, pose = GlassesPose.origin(8L))
        assertTrue(guidance.accept(projection(rebuilt, rebuilt), 8_510))
        assertEquals("请停下，等待眼镜方向重新标定", guidance.update(8_510, 0f, true).text)
    }

    @Test
    fun newerDepthCanProtectAgainstAnObstacleBeforeMatchingPoseArrives() {
        val capture = observe(0)
        assertTrue(guidance.accept(projection(capture, capture), 20))
        guidance.observeDepth(600, GlassesObstacleGuidance.Observation(2f, .50f, 2f, 600))
        observe(500, front = 2f)
        assertEquals("请停下，前方有近障", guidance.update(650, 0f).text)
    }

    @Test
    fun phoneStopOverridesAnAcceptedPlanAndWaitsForTwoNewClearFrames() {
        guidance.phoneCamera = true
        val capture = phoneView(0, observeDepth = false)
        assertTrue(guidance.accept(projection(capture, capture), 25))
        assertEquals("直走", guidance.update(25, 0f).text)
        phoneView(400, front = 0.9f)
        assertEquals("直走", guidance.update(400, 0f).text)
        phoneView(600, front = 0.55f)
        assertEquals(GlassesObstacleGuidance.Cue.STOP.text, guidance.update(600, 0f).text)
        assertEquals(GlassesObstacleGuidance.Cue.STOP, guidance.previewCue(600))
        phoneView(800, front = 0.80f)
        assertEquals(GuidanceLevel.DANGER, guidance.update(800, 0f).level)
        phoneView(1_000, front = 0.95f)
        assertEquals(GuidanceLevel.DANGER, guidance.update(1_000, 0f).level)
        assertEquals(GuidanceLevel.DANGER, guidance.update(1_010, 0f).level)
        phoneView(1_200, front = 0.94f)
        assertEquals("直走", guidance.update(1_200, 0f).text)
    }

    @Test
    fun phoneStopsBeforePoseMapAndHeadingAreReady() {
        guidance.phoneCamera = true
        guidance.observeViewDirection(0f)
        guidance.observeDepth(100, GlassesObstacleGuidance.Observation(2f, 0.65f, 2f, 100, 0f))
        val stop = guidance.update(620, Float.NaN, headingAlignmentNeeded = true)
        assertEquals(GlassesObstacleGuidance.Cue.STOP.text, stop.text)
        assertEquals(GuidanceLevel.DANGER, stop.level)
        assertEquals(100L, stop.stopDepth!!.capturedAt)
    }

    @Test
    fun phoneRejectsExpiredInvalidAndOtherViewSamplesBeforeStopping() {
        guidance.phoneCamera = true
        guidance.observeViewDirection(0f)
        guidance.observeDepth(0, GlassesObstacleGuidance.Observation(2f, 0.45f, 2f, 0, 0f))
        assertEquals(GuidanceLevel.MUTED, guidance.update(1500, 0f).level)
        guidance.observeDepth(1510, GlassesObstacleGuidance.Observation(0.4f, Float.NaN, 2f, 1510, 0f))
        assertEquals(GuidanceLevel.MUTED, guidance.update(1520, 0f).level)
        guidance.observeDepth(1550, GlassesObstacleGuidance.Observation(2f, 0.45f, 2f, 1550, 25f))
        assertEquals(GuidanceLevel.MUTED, guidance.update(1560, 0f).level)
    }

    @Test
    fun phoneCannotResumeWithDepthLossOrAfterOnlyOneClearFrameFollowingAReset() {
        guidance.phoneCamera = true
        phoneView(0, front = 0.50f)
        assertEquals(GuidanceLevel.DANGER, guidance.update(0, 0f).level)
        phoneView(400, front = 0.90f)
        assertEquals(GuidanceLevel.DANGER, guidance.update(400, 0f).level)
        assertEquals(GuidanceLevel.DANGER, guidance.update(1900, 0f).level)
        guidance.reset(keepPhoneDepthStop = true)
        assertEquals(GuidanceLevel.DANGER, guidance.update(1910, 0f).level)
        phoneView(2000, front = 0.90f)
        assertEquals(GuidanceLevel.DANGER, guidance.update(2000, 0f).level)
        phoneView(2400, front = 0.95f)
        assertEquals(GuidanceLevel.MUTED, guidance.update(2400, 0f).level)
        phoneView(2800, front = 0.55f)
        assertEquals(GuidanceLevel.DANGER, guidance.update(2800, 0f).level)
        guidance.reset()
        assertEquals(GuidanceLevel.MUTED, guidance.update(2810, 0f).level)
    }

    @Test
    fun phoneKeepsTheLastMeasuredGridWhenARebuiltMapHasNoObservations() {
        guidance.phoneCamera = true
        val original = phoneView(0)
        val previous = arrayOf(intArrayOf(0, 90, -1))
        assertTrue(guidance.accept(
            GlassesSemanticMap.Projection(straight, original.evidence, original, 0f, previous), 0))
        val rebuilt = phoneView(600).copy(pose = GlassesPose.origin(99)).also(guidance::observeView)
        val unknown = arrayOf(intArrayOf(-1, -1, -1))
        val empty = GlassesSemanticMap.Projection(straight, rebuilt.evidence, rebuilt, 0f, unknown)
        assertTrue(guidance.accept(empty, 600))
        val display = guidance.visibleResult(empty)
        assertTrue(display.visualizationGrid.contentDeepEquals(previous))
        assertFalse(display.planned)
        assertEquals("", guidance.update(600, 0f).text)
    }

    @Test
    fun phoneSkipsFollowingAnUnavailableBlockedOrTooShortPath() {
        guidance.phoneCamera = true
        val capture = phoneView(0)
        assertEquals(GuidanceLevel.MUTED, guidance.update(0, 0f).level)
        val invalid = listOf(
            LocalPlanner.PathResult.waitingForTarget(),
            LocalPlanner.PathResult(emptyList(), false),
            LocalPlanner.PathResult(path, true, 0f, true, 0, 0, 1),
            LocalPlanner.PathResult(path.take(1), true, 0f, false, 0, 0, 0)
        )
        for (result in invalid) {
            assertTrue(guidance.accept(projection(capture, capture, result), 10))
            assertEquals(GuidanceLevel.MUTED, guidance.update(10, 0f).level)
        }
    }

    @Test
    fun phoneKeepsValidatedPlanThroughSmallGpsBearingJitter() {
        guidance.phoneCamera = true
        val capture = phoneView(0)
        assertTrue(guidance.accept(projection(capture, capture), 25))
        assertEquals("直走", guidance.update(25, 2f).text)
        assertEquals("", guidance.update(50, 20f).text)
    }

    @Test
    fun phoneWaitsThroughTrackingLossAndResumesWithReprojectedMap() {
        guidance.phoneCamera = true
        assertEquals(GuidanceLevel.MUTED, guidance.update(0, 0f).level)
        val original = phoneView(0)
        assertTrue(guidance.accept(projection(original, original), 25))
        assertEquals("直走", guidance.update(25, 0f).text)

        val lost = phoneView(500).copy(pose = null).also(guidance::observeView)
        assertFalse(guidance.accept(projection(original, lost), 500))
        assertEquals(GuidanceLevel.MUTED, guidance.update(500, 0f).level)

        val recovered = phoneView(900).copy(pose = GlassesPose.origin(8L)).also(guidance::observeView)
        assertFalse(guidance.accept(projection(original, original), 900))
        assertEquals("", guidance.update(900, 0f).text)
        assertTrue(guidance.accept(projection(original, recovered), 900))
        assertEquals("直走", guidance.update(900, 0f).text)
    }

    @Test
    fun phoneFollowsAnInPlaceTurnDuringADepthGapUntilFreshNearDepth() {
        guidance.phoneCamera = true
        val capture = phoneView(0)
        val largeTurn = LocalPlanner.PathResult(path, true, -100f, false, 0, 0, 0)
        assertTrue(guidance.accept(projection(capture, capture, largeTurn), 0))
        assertEquals("原地右转100度", guidance.update(0, 0f).text)
        val late = phoneView(1540, observeDepth = false)
        assertTrue(guidance.accept(projection(capture, late, largeTurn), 1540))
        assertEquals("原地右转100度", guidance.update(1540, 0f).text)
        phoneView(1570, front = 0.5f)
        assertEquals(GlassesObstacleGuidance.Cue.STOP.text, guidance.update(1570, 0f).text)
    }

    @Test
    fun phoneMapExpiresSixtySecondsAfterReadyAndRetainsTheGrid() {
        guidance.phoneCamera = true
        val capture = phoneView(0, observeDepth = false)
        val grid = arrayOf(intArrayOf(-1, 90, 0))
        val readyAt = 5_000L
        val validUntil = 64_999L
        val current = phoneView(validUntil, observeDepth = false)
        val plan = GlassesSemanticMap.Projection(straight, capture.evidence, current, 0f, grid, readyAt)
        assertTrue(guidance.accept(plan, validUntil))
        assertEquals("直走", guidance.update(validUntil, 0f).text)
        phoneView(validUntil + 1, observeDepth = false)
        assertFalse(guidance.accept(plan, validUntil + 1))
        assertEquals(GuidanceLevel.MUTED, guidance.update(validUntil + 1, 0f).level)
        val held = guidance.retainedMap(validUntil + 1)!!
        assertFalse(held.planned)
        assertTrue(held.visualizationGrid.contentDeepEquals(grid))
    }

    @Test
    fun phoneChecksPoseAndTargetReceiptSeparatelyFromMapAge() {
        guidance.phoneCamera = true
        val capture = phoneView(0, observeDepth = false)
        val targetExpires = phoneView(9_999, observeDepth = false)
            .copy(routeBearingAt = 0).also(guidance::observeView)
        assertTrue(guidance.accept(projection(capture, targetExpires), 9_999))
        assertEquals("直走", guidance.update(9_999, 0f).text)
        assertEquals(GuidanceLevel.MUTED, guidance.update(10_000, 0f).level)

        val poseExpires = phoneView(10_999, observeDepth = false)
            .copy(poseReceivedAt = 1_000).also(guidance::observeView)
        assertTrue(guidance.accept(projection(capture, poseExpires), 10_999))
        assertEquals("直走", guidance.update(10_999, 0f).text)
        assertEquals(GuidanceLevel.MUTED, guidance.update(11_000, 0f).level)
    }

    @Test
    fun phoneRemovesThePriorPathWhenTurnHasNotYetBeenReprojected() {
        guidance.phoneCamera = true
        val capture = phoneView(0)
        val occupancy = arrayOf(intArrayOf(-1, 90, 0))
        assertTrue(guidance.accept(GlassesSemanticMap.Projection(straight, capture.evidence, capture, 0f, occupancy), 0))
        guidance.observeView(capture.copy(evidence = FrameEvidence(0.6, 0, 600), pose = turn()))
        val held = guidance.retainedMap(610)!!
        assertTrue(held.visualizationGrid.contentDeepEquals(occupancy))
        assertFalse(held.planned)
    }

    private fun phoneView(time: Long, front: Float = 2f, observeDepth: Boolean = true) =
        GlassesSemanticMap.View(FrameEvidence(time / 1000.0, 0L, time), origin, 0f, 0f, true,
            phoneCamera = true).also {
                guidance.observeView(it)
                guidance.observeViewDirection(0f)
                if (observeDepth) guidance.observeDepth(time,
                    GlassesObstacleGuidance.Observation(2f, front, 2f, time, 0f))
            }

    private fun turn(): GlassesPose {
        val angle = Math.toRadians(30.0)
        val c = cos(angle)
        val s = sin(angle)
        return GlassesPose(7L, doubleArrayOf(c, 0.0, s, 0.0, 1.0, 0.0, -s, 0.0, c),
            doubleArrayOf(0.0, 0.0, 0.3), 100)
    }

    private fun observe(time: Long, pose: GlassesPose? = origin, front: Float = 2f, right: Float = 2f) =
        GlassesSemanticMap.View(FrameEvidence(time / 1000.0, 0L, time), pose, 0f, 0f, true)
            .also { guidance.observe(it, GlassesObstacleGuidance.Observation(2f, front, right, time)) }

    private fun projection(capture: GlassesSemanticMap.View, latest: GlassesSemanticMap.View,
                           result: LocalPlanner.PathResult = straight) =
        GlassesSemanticMap.Projection(result, capture.evidence, latest, 0f)
}
