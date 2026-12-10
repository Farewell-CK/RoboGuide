package com.elabrador.mobilenavigation

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt

class GlassesSemanticMapTest {
    @Test
    fun phoneDisplaysMeasuredSparseCellsWithoutChangingPlannerCosts() {
        val leaves = floatArrayOf(.4f, 1f, -.8f, .95f, 200f, 100f, 50f, .9f)
        val color = MapTransform.sourceLookupColor(200, 100, 50)
        val config = mapOf(color to 1f)
        val base = MapTransform.sourcePlanningGrid(leaves, 0f, 0f, 0f, 0f, 0f, 0f, config)
        val phone = MapTransform.sourcePlanningGrid(leaves, 0f, 0f, 0f, 0f, 0f, 0f, config, true)
        assertTrue(phone.displayCost.count { it >= 0 } > base.displayCost.count { it >= 0 })
        assertArrayEquals(base.cost, phone.cost)
        assertTrue(phone.displayCost.count { it < 0 } > 6000)
    }

    @Test
    fun compassAlignmentAccountsForCameraTurningAcrossNorth() {
        val before = GlassesPose.origin(4)
        val angle = Math.toRadians(20.0)
        val c = cos(angle)
        val s = sin(angle)
        val after = GlassesPose(4, doubleArrayOf(c, 0.0, s, 0.0, 1.0, 0.0, -s, 0.0, c),
            DoubleArray(3), 80)
        val original = GlassesSemanticMap.HeadingReference(before, 350f)
        assertTrue(GlassesSemanticMap.headingsAgree(original, GlassesSemanticMap.HeadingReference(after, 10f)))
        assertFalse(GlassesSemanticMap.headingsAgree(original, GlassesSemanticMap.HeadingReference(after, 40f)))
        assertFalse(GlassesSemanticMap.headingsAgree(original,
            GlassesSemanticMap.HeadingReference(GlassesPose.origin(5), 350f)))
    }

    @Test
    fun levelsPriorVoxelsAndCurrentPoseWithTheSameConfirmedGroundPlane() {
        val gravity = GlassesMapGravity()
        val camera = GlassesSemanticMap.cameraToWorld(GlassesPose.origin(1))
        val nx = 0.12
        val ny = 0.36
        val nz = sqrt(1.0 - nx * nx - ny * ny)
        val color = 59
        val cloud = SemanticPointCloud.Data(FloatArray(83 * 83 * 3),
            IntArray(83 * 83) { color }, FloatArray(83 * 83) { 0.9f })
        for (index in cloud.confidence.indices) {
            val x = -1.05 + index % 83 * 0.025
            val y = 0.8 + index / 83 * 0.031
            val z = -(1.35 + nx * x + ny * y) / nz
            cloud.xyz[index * 3] = x.toFloat()
            cloud.xyz[index * 3 + 1] = -z.toFloat()
            cloud.xyz[index * 3 + 2] = y.toFloat()
        }
        assertFalse(gravity.observe(cloud, camera, intArrayOf(color + 1)))
        assertFalse(gravity.observe(cloud, camera, intArrayOf(color)))
        assertTrue(gravity.observe(cloud, camera, intArrayOf(color)))
        val sample = cloud.xyz.copyOfRange(0, 3)
        val leaves = floatArrayOf(sample[0], sample[2], -sample[1], 0.9f, 200f, 180f, 160f, 1f)
        gravity.alignLeaves(leaves)
        val matrix = gravity.alignPose(camera)
        val pointAt = FloatArray(3) { row ->
            matrix[row * 4] * sample[0] + matrix[row * 4 + 1] * sample[1] +
                matrix[row * 4 + 2] * sample[2] + matrix[row * 4 + 3]
        }
        assertArrayEquals(pointAt, leaves.copyOf(3), 0.0001f)
        assertEquals(-1.35f, leaves[2], 0.001f)
        assertArrayEquals(floatArrayOf(0.9f, 200f, 180f, 160f, 1f), leaves.copyOfRange(3, 8), 0f)
    }

    @Test
    fun sameWorldObstacleStaysAlignedAcrossRGBDFramesAndRotatesInTheSourceGrid() {
        val before = GlassesPose.origin(1)
        val angle = Math.toRadians(32.0)
        val c = cos(angle)
        val s = sin(angle)
        val after = GlassesPose(1, doubleArrayOf(c, 0.0, s, 0.0, 1.0, 0.0, -s, 0.0, c),
            doubleArrayOf(0.2, 0.0, 0.3), 60)
        fun mapped(pose: GlassesPose, x: Double, y: Double, z: Double): FloatArray {
            val matrix = GlassesSemanticMap.cameraToWorld(pose)
            return FloatArray(3) {
                val row = it * 4
                (matrix[row] * x + matrix[row + 1] * y + matrix[row + 2] * z + matrix[row + 3]).toFloat()
            }
        }
        val first = mapped(before, 0.0, 0.6, 2.0)
        val second = mapped(after, c * -0.2 - s * 1.7, 0.6, s * -0.2 + c * 1.7)
        assertArrayEquals(floatArrayOf(0f, 2f, -.6f), first, .0001f)
        assertArrayEquals(first, second, .0001f)

        // Two camera views contribute different neighboring occupied voxels to the same map.
        val voxels = ArrayList<Float>()
        for (row in 0..6) for (col in -3..3) {
            val camera = if (col < 0) first else second
            voxels += listOf(camera[0] + 0.2f * col, camera[1] + 0.2f * row,
                camera[2], 1f, 255f, 0f, 0f, 1f)
        }
        val leaves = voxels.toFloatArray()
        val color = MapTransform.sourceLookupColor(255, 0, 0)
        val base = MapTransform.sourcePlanningGrid(leaves, 0f, 0f, 0f, 0f, mapOf(color to 1f))
        val rotated = MapTransform.sourcePlanningGrid(leaves, 0f, 0f, 0f,
            0.2f, 0.3f, -angle.toFloat(), mapOf(color to 1f))
        assertTrue(base.known > 0)
        assertTrue(rotated.known > 0)
        fun centerColumn(grid: MapTransform.Grid) = grid.displayCost.indices
            .filter { grid.displayCost[it] == 100 }.map { it % MapTransform.WIDTH }.average()
        assertEquals(40.0, centerColumn(base), 2.0)
        assertTrue(centerColumn(rotated) < centerColumn(base) - 3)
    }
}
