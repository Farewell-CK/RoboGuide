package com.seaway.guideassistant.naviindoor.core

import com.elabrador.mobilenavigation.PhoneVioCoordinates
import org.junit.Assert.*
import org.junit.Test

class VioCoordinatesTest {
    // Upright rear camera facing world +Y; its image-down axis points world -Z.
    private fun matrix(y: Float = 4f, z: Float = 2f) = floatArrayOf(
        1f, 0f, 0f, 3f,
        0f, 0f, 1f, y,
        0f, -1f, 0f, z,
        0f, 0f, 0f, 1f)
    private fun observation(at: Long, transform: FloatArray): VioObservation {
        val p = PhoneVioCoordinates.fromCameraToWorld(transform)!!
        return VioObservation(at, VioState.tracking, VioPosition("one-session", p.x, p.y, p.z), p.forwardX, p.forwardY, 80)
    }
    @Test fun nativeGravityAlignedYStaysHorizontalAndZStaysVertical() {
        val p = PhoneVioCoordinates.fromCameraToWorld(matrix())!!
        assertEquals(3.0, p.x, 0.0); assertEquals(4.0, p.y, 0.0); assertEquals(2.0, p.z, 0.0)
        assertEquals(0.0, p.forwardX, 0.0); assertEquals(1.0, p.forwardY, 0.0)
    }
    @Test fun forwardWalkingAlongNativeYCanPayForAReference() {
        val gate = VioRouteGate(); gate.accept(observation(1000, matrix()))
        assertTrue(gate.evaluate(observation(2000, matrix(y = 4.3f)), 2000).permits(.22))
    }
    @Test fun liftingPhoneAlongNativeZCannotPayForAReference() {
        val gate = VioRouteGate(); gate.accept(observation(1000, matrix()))
        assertFalse(gate.evaluate(observation(2000, matrix(z = 2.3f)), 2000).permits(.22))
    }
}
