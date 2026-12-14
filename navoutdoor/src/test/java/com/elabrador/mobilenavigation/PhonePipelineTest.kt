package com.elabrador.mobilenavigation

import com.elabrador.mobilenavigation.PhoneVisualInertialTracker.Progress
import org.junit.Assert.*
import org.junit.Test
import java.util.Random
import java.util.concurrent.CompletableFuture

class PhonePipelineTest {
    @Test fun diagnosticsSeparateMissingImuWeakTextureAndSolverDelay() {
        fun progress(gyro: Long = 4999, accel: Long = 4999, last: Long = 4900,
                     since: Long = -1, ready: Boolean = false, failed: Boolean = false) =
            PhoneVisualInertialTracker.progress(failed, ready, 5000, gyro, accel, last, since)
        assertEquals(Progress.FAILED, progress(failed = true))
        assertEquals(Progress.IMU, progress(gyro = -1))
        assertEquals(Progress.IMU, progress(accel = 4000))
        assertEquals(Progress.SOLVER, progress(last = 4000))
        assertEquals(Progress.FEATURES, progress(since = 4400))
        assertEquals(Progress.INITIALIZING, progress(since = 4800))
        assertEquals(Progress.READY, progress(ready = true))
    }

    @Test fun rgbPackingPreservesAllBytes() {
        val values = IntArray(448*336) { it * 0x1234567 }
        val actual = SemanticSegmenter.packPhoneRgb(values)
        for (i in values.indices) for (j in 0..2)
            assertEquals((values[i] ushr (16-8*j)).toByte(), actual[i*3+j])
    }

    @Test fun lateFailedOrCancelledFitUsesSynchronousFallback() {
        val task = CompletableFuture<SourceGroundConfidence.Plane>()
        assertNull(SemanticSegmenter.completedPlane(task))
        task.completeExceptionally(IllegalStateException("failed"))
        assertNull(SemanticSegmenter.completedPlane(task))
        val cancelled = CompletableFuture<SourceGroundConfidence.Plane>()
        cancelled.cancel(false)
        assertNull(SemanticSegmenter.completedPlane(cancelled))
    }

    @Test fun splitFitMatchesOriginalWithIdenticalDraws() {
        val xyz = FloatArray(3000) { i ->
            when (i%3) { 0 -> (i%107)*.01f; 1 -> (i%89)*.01f; else -> if (i%7 == 0) 4f else 2f }
        }
        val transform = FloatArray(16) { if (it%5==0) 1f else 0f }
        fun cloud() = SemanticPointCloud.Data(xyz,IntArray(1000){it%2},FloatArray(1000){.8f})
        for (seed in 1L..10L) {
            val a=cloud()
            val b=cloud()
            val direct=SourceGroundConfidence.apply(a, transform, intArrayOf(1), xyz, Random(seed))
            val fit=SourceGroundConfidence.fitPlane(xyz, Random(seed), false)
            val split=SourceGroundConfidence.applyPlane(b, transform, intArrayOf(1), fit)
            assertTrue(split.boostedPoints>0)
            assertEquals(direct.inliers, split.inliers)
            assertArrayEquals(a.confidence, b.confidence, 0f)
        }
    }
}
