package com.seaway.guideassistant.naviindoor.core

import org.junit.Assert.*
import org.junit.Test

class WalkingPulseTest {
    @Test fun stationaryNoiseDoesNotRegisterWalking() {
        val detector = WalkingPulse()
        repeat(100) { assertFalse(detector.observe(if (it % 2 == 0) .2 else -.2, it * 20L)) }
    }
    @Test fun singleShakeDoesNotRegisterWalking() {
        val detector = WalkingPulse()
        assertFalse(detector.observe(2.0, 1000))
        assertFalse(detector.observe(-1.0, 1150))
        assertFalse(detector.observe(.1, 1800))
    }
    @Test fun walkingCadenceIsDetectedWithoutActivityPermission() {
        val detector = WalkingPulse()
        detector.observe(2.0, 1000); detector.observe(-1.0, 1150)
        detector.observe(2.0, 1600)
        assertTrue(detector.observe(-1.0, 1750))
        detector.observe(2.0, 2200)
        assertTrue(detector.observe(-1.0, 2350))
    }
    @Test fun isolatedPulsesAfterPauseDoNotRegisterWalking() {
        val detector = WalkingPulse()
        detector.observe(2.0, 1000); detector.observe(-1.0, 1150)
        detector.observe(2.0, 5000)
        assertFalse(detector.observe(-1.0, 5150))
        detector.reset()
        detector.observe(2.0, 6000)
        assertFalse(detector.observe(-1.0, 6150))
    }
}
