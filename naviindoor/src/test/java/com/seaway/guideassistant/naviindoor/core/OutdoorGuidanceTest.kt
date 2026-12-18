package com.seaway.guideassistant.naviindoor.core

import org.junit.Assert.*
import org.junit.Test

class OutdoorGuidanceTest {
    private fun v(i: Int) = List(768) { if (it == i) 1.0 else 0.0 }
    private fun session(turn: Boolean = false) = OutdoorRouteSession(
        IndoorPath("r", "示例店铺", "s", "e", (0..11).map { i ->
            Waypoint("p$i", i, v(i), if (turn && i >= 3) 90.0 else 0.0,
                if (turn && i == 3) Turn.right else Turn.straight)
        }), "示例店铺")
    @Test fun aTurnInTheNextReferenceIsAnnouncedWhenTheRecordedDistanceIsClose() {
        fun v(i: Int) = List(768) { if (it == i) 1.0 else 0.0 }
        val points = listOf(Waypoint("a", 0, v(0), 0.0), Waypoint("b", 1, v(1), 0.0),
            Waypoint("c", 2, v(2), 90.0, Turn.right), Waypoint("d", 3, v(3), 90.0))
        val guidance = OutdoorGuidance(points)
        val u = NavigationUpdate("", 1, 1, NavigationPhase.navigating,
            MatchDecision(MatchReason.accepted), mapOf(1 to .86), turnDistanceMeters = 8.0)
        assertEquals("直行", guidance.update(1, 0, false, u, 0.0, 1000).text)
        assertEquals("前方右转", guidance.update(1, 0, false, u.copy(turnDistanceMeters = 2.8), 0.0, 1800).text)
    }

    @Test fun matchedStationaryAnchorKeepsWalkInstructionWithoutInventingProgress() {
        val s = session()
        s.observe(v(0), "", 1000, 0, 0.0)
        assertEquals(OutdoorGuideMode.walk, s.observe(v(0), "", 1500, 0, 0.0).guideMode)
        repeat(5) {
            val u = s.observe(v(0), "", 2500 + it * 1000L, 0, 0.0)
            assertEquals(1, u.accepted); assertEquals(OutdoorGuideMode.walk, u.guideMode)
            assertEquals("直行", u.text)
        }
    }
    @Test fun briefVisualDropoutSlowsThenPersistentLossStopsAndRequiresRecovery() {
        val s = session()
        s.observe(v(0), "", 1000, 0, 0.0); s.observe(v(0), "", 1500, 0, 0.0)
        assertEquals(OutdoorGuideMode.slow, s.observe(v(100), "", 2500, 0, 0.0).guideMode)
        assertEquals(OutdoorGuideMode.stop, s.observe(v(100), "", 6500, 0, 0.0).guideMode)
        assertEquals(OutdoorGuideMode.stop, s.observe(v(0), "", 7000, 0, 0.0).guideMode)
        assertEquals(OutdoorGuideMode.walk, s.observe(v(0), "", 7500, 0, 0.0).guideMode)
    }
    @Test fun prepareAndActualTurnAreDifferentInstructions() {
        val s = session(true)
        s.observe(v(0), "", 1000, 0, 0.0); s.observe(v(0), "", 1500, 0, 0.0)
        s.observe(v(1), "", 2500, 1, 0.0)
        val prepare = s.observe(v(1), "", 3000, 1, 0.0)
        assertEquals(OutdoorGuideMode.prepareTurn, prepare.guideMode)
        assertTrue(prepare.text.contains("右转"))
        s.observe(v(2), "", 4000, 2, 0.0)
        val corner = s.observe(v(2), "", 4500, 2, 0.0)
        assertEquals(OutdoorGuideMode.turnNow, corner.guideMode)
        assertEquals("右转", corner.text)
        s.observe(v(3), "", 5500, 2, 90.0)
        assertEquals(OutdoorGuideMode.walk, s.observe(v(3), "", 6000, 2, 90.0).guideMode)
    }
    @Test fun wrongHeadingAndMissingHeadingGiveExplicitStop() {
        val s = session()
        s.observe(v(0), "", 1000, 0, 0.0); s.observe(v(0), "", 1500, 0, 0.0)
        assertEquals(OutdoorGuideMode.align, s.observe(v(0), "", 2500, 0, 90.0).guideMode)
        assertEquals(OutdoorGuideMode.stop, s.observe(v(0), "", 3000, 0, null).guideMode)
    }
    @Test fun lostCornerViewMustNotIssueUnverifiedTurn() {
        val s = session(true)
        s.observe(v(0), "", 1000, 0, 0.0); s.observe(v(0), "", 1500, 0, 0.0)
        s.observe(v(1), "", 2500, 1, 0.0); s.observe(v(1), "", 3000, 1, 0.0)
        s.observe(v(2), "", 4000, 2, 0.0); s.observe(v(2), "", 4500, 2, 0.0)
        assertEquals(OutdoorGuideMode.stop, s.observe(v(100), "", 5500, 2, 0.0).guideMode)
    }
    @Test fun pauseDoesNotResumeWalkWithOneUnverifiedFrame() {
        val s = session()
        s.observe(v(0), "", 1000, 0, 0.0); s.observe(v(0), "", 1500, 0, 0.0)
        s.interrupt()
        assertEquals(OutdoorGuideMode.stop, s.observe(v(0), "", 2500, 0, 0.0).guideMode)
    }
}
