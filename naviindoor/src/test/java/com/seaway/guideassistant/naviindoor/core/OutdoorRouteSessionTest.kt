package com.seaway.guideassistant.naviindoor.core

import org.junit.Assert.*
import org.junit.Test

class OutdoorRouteSessionTest {
    private fun vector(axis: Int = 0) = List(768) { if (it == axis) 1.0 else 0.0 }
    private fun path() = IndoorPath("demo", "目标商店", "start", "door",
        (0..4).map { Waypoint("p" + it, it, vector(it), 0.0) })

    @Test fun signRequiresFullConfiguredText() {
        assertTrue(shopSignMatches("示例咖啡", "欢迎光临\n示例 咖啡"))
        assertFalse(shopSignMatches("示例咖啡", "邻家咖啡"))
        assertFalse(shopSignMatches("店", "任何店"))
    }
    @Test fun doorNeedsTwoIndependentFrames() {
        val door = OutdoorDoorConfirmation(List(3) { vector() }, "示例商店")
        assertFalse(door.observe(vector(), "示例商店", 1000, 0.0, 0.0).arrived)
        assertFalse(door.observe(vector(), "示例商店", 1000, 0.0, 0.0).arrived)
        assertTrue(door.observe(vector(), "示例商店", 2500, 0.0, 0.0).arrived)
    }
    @Test fun wrongSignWrongViewWrongHeadingAndStaleFrameBreakConfirmation() {
        val door = OutdoorDoorConfirmation(List(3) { vector() }, "示例商店")
        assertFalse(door.observe(vector(), "隔壁商店", 2500, 0.0, 0.0).arrived)
        assertFalse(door.observe(vector(), "示例商店", 4000, 0.0, 0.0).arrived)
        assertFalse(door.observe(vector(1), "示例商店", 5500, 0.0, 0.0).arrived)
        door.observe(vector(), "示例商店", 7000, 0.0, 0.0)
        assertFalse(door.observe(vector(), "示例商店", 8500, 90.0, 0.0).arrived)
        door.observe(vector(), "示例商店", 10000, 0.0, 0.0)
        assertFalse(door.observe(vector(), "示例商店", 26000, 0.0, 0.0).arrived)
    }
    @Test fun terminalViewAtStartCannotSkipRoute() {
        val session = OutdoorRouteSession(path(), "目标商店")
        repeat(6) {
            val update = session.observe(vector(4), "目标商店", 1000L + it * 1500, it, 0.0)
            assertEquals(0, update.accepted)
            assertFalse(update.arrived)
        }
    }
    @Test fun routeCompletionStillNeedsDoorAndSign() {
        val session = OutdoorRouteSession(path(), "目标商店")
        var time = 1000L
        var update: OutdoorRouteUpdate? = null
        for (point in 0..4) {
            session.confirmMovement()
            repeat(2) {
                update = session.observe(vector(point), "目标商店", time, point, 0.0)
                time += 1500
                assertFalse(update!!.arrived)
            }
        }
        assertEquals(5, update!!.accepted)
        assertFalse(session.observe(vector(4), "隔壁商店", time, 5, 0.0).arrived)
        assertFalse(session.observe(vector(4), "目标商店", time + 1500, 5, 0.0).arrived)
        assertTrue(session.observe(vector(4), "目标商店", time + 3000, 5, 0.0).arrived)
        session.interrupt()
        assertFalse(session.observe(vector(4), "目标商店", time + 4500, 5, 0.0).arrived)
    }
    @Test fun wrongHeadingBlocksProgress() {
        val session = OutdoorRouteSession(path(), "目标商店")
        repeat(4) { assertEquals(0, session.observe(vector(), "", it * 1500L, it, 90.0).accepted) }
    }
    @Test fun unchangedStationaryViewCannotAdvanceToNextPoint() {
        val session = OutdoorRouteSession(path(), "目标商店")
        session.observe(vector(), "", 1000, 0, 0.0)
        assertEquals(1, session.observe(vector(), "", 2500, 0, 0.0).accepted)
        repeat(5) { assertEquals(1, session.observe(vector(), "", 4000L + it * 1500, 0, 0.0).accepted) }
    }
    @Test fun visuallyDistinctProgressWorksWithoutHardwareStepsOrManualButton() {
        val session = OutdoorRouteSession(path(), "目标商店")
        session.observe(vector(), "", 1000, 0, 0.0)
        session.observe(vector(), "", 2500, 0, 0.0)
        assertEquals(1, session.observe(vector(1), "", 4000, 0, 0.0).accepted)
        assertEquals(1, session.observe(vector(1), "", 5500, 0, 0.0).accepted)
        assertEquals(2, session.observe(vector(1), "", 6500, 0, 0.0).accepted)
    }
    @Test fun branchSuffixDoesNotHaveToAppearOnStorefront() {
        assertEquals("蜜雪冰城", storefrontName("蜜雪冰城（正商木华广场店）"))
        assertTrue(shopSignMatches("蜜雪冰城(正商木华广场店)", "蜜雪冰城"))
        assertFalse(shopSignMatches("蜜雪冰城", "隔壁咖啡"))
    }
    @Test fun oneOcrSubstitutionNeedsTwoObservations() {
        val door = OutdoorDoorConfirmation(listOf(vector()), "蜜雪冰城")
        assertEquals(SignMatch.possible, shopSignMatch("蜜雪冰城", "蜜雪水城"))
        assertFalse(door.observe(vector(), "蜜雪水城", 1000, 0.0, 0.0).arrived)
        assertFalse(door.observe(vector(), "蜜雪水城", 2500, 0.0, 0.0).arrived)
        assertTrue(door.observe(vector(), "", 4000, 0.0, 0.0).arrived)
        assertEquals(SignMatch.none, shopSignMatch("蜜雪冰城", "蜜画水城"))
    }
    @Test fun signAndEntranceCanBeObservedInSeparateFrames() {
        val door = OutdoorDoorConfirmation(listOf(vector()), "蜜雪冰城")
        val sign = door.observe(vector(1), "蜜雪冰城", 1000, 0.0, 0.0)
        assertEquals(DoorReason.view, sign.reason)
        assertTrue(sign.signSeen)
        assertFalse(door.observe(vector(), "", 2500, 0.0, 0.0).arrived)
        assertTrue(door.observe(vector(), "", 4000, 0.0, 0.0).arrived)
    }
    @Test fun signEvidenceExpiresAndPauseClearsIt() {
        val door = OutdoorDoorConfirmation(listOf(vector()), "蜜雪冰城")
        door.observe(vector(1), "蜜雪冰城", 1000, 0.0, 0.0)
        assertEquals(DoorReason.sign, door.observe(vector(), "", 47_000, 0.0, 0.0).reason)
        door.observe(vector(1), "蜜雪冰城", 48_000, 0.0, 0.0)
        door.reset()
        assertEquals(DoorReason.sign, door.observe(vector(), "", 49_500, 0.0, 0.0).reason)
    }
    @Test fun duplicateTerminalCapturesDoNotCreateMovementGates() {
        val points = (0..7).map { i -> Waypoint("p" + i, i, vector(if (i < 3) i else 3), 0.0) }
        val compacted = compactOutdoorPath(path().copy(waypoints = points))
        assertEquals(4, compacted.waypoints.size)
        assertEquals("p7", compacted.waypoints.last().id)
        assertEquals((0..3).toList(), compacted.waypoints.map { it.sequence })
    }
    @Test fun missingArrivalConditionIsReported() {
        val door = OutdoorDoorConfirmation(listOf(vector()), "蜜雪冰城")
        assertEquals(DoorReason.sign, door.observe(vector(), "", 1000, 0.0, 0.0).reason)
        assertEquals(DoorReason.heading, door.observe(vector(), "蜜雪冰城", 2500, 100.0, 0.0).reason)
        assertEquals(DoorReason.view, door.observe(vector(1), "", 4000, 0.0, 0.0).reason)
    }
    @Test fun explicitDoorCaptureIsUsedInsteadOfLastWalkingFrame() {
        val session = OutdoorRouteSession(path(), "目标商店", listOf(vector(7)), 30.0)
        var time = 1000L
        for (point in 0..4) {
            repeat(2) {
                session.observe(vector(point), "", time, point + 1, 0.0)
                time += 1500
            }
        }
        assertEquals(DoorReason.view, session.observe(vector(4), "目标商店", time, 6, 30.0).doorReason)
        assertFalse(session.observe(vector(7), "", time + 1500, 6, 30.0).arrived)
        assertTrue(session.observe(vector(7), "", time + 3000, 6, 30.0).arrived)
    }

    @Test fun pastCornerViewRecoversOnlyAfterTurnHeadingAndTwoFreshFrames() {
        val points = (0..5).map { i ->
            Waypoint("p" + i, i, vector(i), if (i >= 3) 90.0 else 0.0,
                if (i == 3) Turn.right else Turn.straight)
        }
        val session = OutdoorRouteSession(path().copy(waypoints = points), "目标商店")
        session.observe(vector(), "", 1000, 0, 0.0)
        assertEquals(1, session.observe(vector(), "", 2500, 0, 0.0).accepted)
        assertEquals(1, session.observe(vector(3), "", 4000, 0, 0.0).accepted)
        assertEquals(1, session.observe(vector(4), "", 5500, 0, 90.0).accepted)
        val first = session.observe(vector(3), "", 7000, 5, 90.0)
        assertEquals(3, first.matchedIndex)
        assertEquals(1, first.accepted)
        assertEquals(1, session.observe(vector(3), "", 7000, 5, 90.0).accepted)
        assertEquals(4, session.observe(vector(3), "", 8500, 5, 90.0).accepted)
    }

    @Test fun doorEvidenceCanCompleteNearEndWithoutSkippingEarlierRouteOrUsingPartialSign() {
        val points = (0..5).map { Waypoint("p" + it, it, vector(it), 0.0) }
        val session = OutdoorRouteSession(path().copy(waypoints = points), "蜜雪冰城", listOf(vector(7)), 90.0)
        assertFalse(session.shouldReadSign)
        session.observe(vector(), "", 1000, 0, 0.0)
        session.observe(vector(), "", 2500, 0, 0.0)
        assertNull(session.observe(vector(7), "蜜雪冰城", 4000, 0, 90.0).doorReason)
        session.observe(vector(1), "", 5500, 1, 0.0)
        session.observe(vector(1), "", 7000, 1, 0.0)
        session.observe(vector(2), "", 8500, 2, 0.0)
        assertEquals(3, session.observe(vector(2), "", 10000, 2, 0.0).accepted)
        assertTrue(session.shouldReadSign)
        val partial = session.observe(vector(7), "蜜雪冰", 11500, 2, 90.0)
        assertEquals(DoorReason.sign, partial.doorReason)
        assertFalse(partial.arrived)
        val signOnly = session.observe(vector(6), "蜜雪冰城", 13000, 2, 90.0)
        assertEquals(DoorReason.view, signOnly.doorReason)
        assertFalse(signOnly.arrived)
        assertEquals(DoorReason.heading, session.observe(vector(7), "", 14500, 2, 0.0).doorReason)
        assertFalse(session.observe(vector(7), "", 16000, 2, 90.0).arrived)
        val arrived = session.observe(vector(7), "", 17500, 2, 90.0)
        assertTrue(arrived.arrived)
        assertEquals(3, arrived.accepted)
    }
}
