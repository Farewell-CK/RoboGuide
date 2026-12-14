package com.elabrador.mobilenavigation

import org.junit.Assert.*
import org.junit.Test

class PhoneRerouteTest {
    private val evidence = FrameEvidence(1.0, 3, 1000)
    private val old = GlassesSemanticMap.View(evidence, GlassesPose.origin(2), 10f, 10f, true,
        phoneCamera = true, poseReceivedAt = 1200, routeBearingAt = 1100)
    private val waiting = old.awaitingPhoneRoute(1)

    @Test fun rerouteKeepsTheObservationButCannotReuseTheTargetOrRefreshThePose() {
        assertSame(old.evidence, waiting.evidence)
        assertSame(old.pose, waiting.pose)
        assertFalse(waiting.hasRouteTarget(1400))
        assertFalse(waiting.hasFreshPose(11200))
        assertTrue(waiting.hasFreshPose(11199))
        assertFalse(GlassesSemanticMap.nearby(old, waiting))
    }

    @Test fun latePlanRejectedEvenIfBearingsCoincideButNewPlanMayUseOlderCloud() {
        val now = waiting.copy(routeBearing = 10f, routeBearingAt = 1500)
        val guidance = GlassesNavigationGuidance(.65f, 1.2f).apply { phoneCamera = true }
        val plan = LocalPlanner.PathResult(listOf(floatArrayOf(0f,0f),floatArrayOf(0f,1f)), true, 0f, false,0,0,0)
        val stale = GlassesSemanticMap.Projection(plan, evidence, old, 0f)
        guidance.observeView(now)
        assertFalse(guidance.accept(stale,1600))
        assertTrue(guidance.accept(stale.copy(view = now),1600))
        assertFalse(guidance.accept(stale.copy(view = now.copy(pose = GlassesPose.origin(3))),1600))
        assertFalse(guidance.accept(stale.copy(view = now.copy(evidence = FrameEvidence(1.0,4,1000))),1600))
    }
}
