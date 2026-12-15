package com.elabrador.mobilenavigation

import org.junit.Assert.*
import org.junit.Test

class StartupRotationTest {
    @Test fun detectsSustainedRotationAndExpires() {
        val motion = StartupRotation()
        for (t in 0L..600L step 5L) motion.sample(t*1000000L, 0f, -1.5f, 0f)
        assertTrue(motion.rapid(620))
        assertFalse(motion.rapid(1801))
    }

    @Test fun shortSpikeOrGapDoesNotCountAsSustainedRotation() {
        val motion = StartupRotation()
        for (t in 0L..600L step 5L) motion.sample(t*1000000L, if (t==10L) 3f else .1f, 0f, 0f)
        motion.sample(2000000000L, 2f, 0f, 0f)
        assertFalse(motion.rapid(2000))
    }
}
