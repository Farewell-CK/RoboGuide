package com.elabrador.mobilenavigation

import kotlin.math.abs
import kotlin.math.sqrt
import kotlin.random.Random

/** Estimates vertical from repeated, geometrically consistent walkable surfaces. */
internal class GlassesMapGravity {
    private data class Ground(val x: Double, val y: Double, val z: Double, val offset: Double) {
        fun dot(other: Ground) = x * other.x + y * other.y + z * other.z
    }

    private var previous: Ground? = null
    private var alignment: DoubleArray? = null
    val isAligned: Boolean get() = alignment != null

    fun observe(cloud: SemanticPointCloud.Data, camera: FloatArray, walkable: IntArray): Boolean {
        if (alignment != null) return false
        val plane = fit(cloud, camera, walkable) ?: return false
        val prior = previous
        previous = plane
        if (prior == null || prior.dot(plane) < 0.99 || abs(prior.offset - plane.offset) > 0.25) return false
        return setUpAxis(plane.x, plane.y, plane.z)
    }

    private fun setUpAxis(x: Double, y: Double, z: Double): Boolean {
        val length = sqrt(1.0 - x * x)
        if (length < 0.15) return false
        val rightY = -x * y / length
        val rightZ = -x * z / length
        alignment = doubleArrayOf(
            length, rightY, rightZ,
            y * rightZ - z * rightY, z * length - x * rightZ, x * rightY - y * length,
            x, y, z
        )
        return true
    }

    fun alignPose(camera: FloatArray): FloatArray {
        val rotation = alignment ?: return camera
        val result = camera.clone()
        for (row in 0..2) for (col in 0..3) {
            val i = row * 3
            result[row * 4 + col] = (rotation[i] * camera[col] +
                rotation[i + 1] * camera[4 + col] + rotation[i + 2] * camera[8 + col]).toFloat()
        }
        return result
    }

    fun alignLeaves(leaves: FloatArray) {
        val rotation = alignment ?: return
        for (i in leaves.indices step 8) {
            val x = leaves[i]
            val y = leaves[i + 1]
            val z = leaves[i + 2]
            for (row in 0..2) {
                val r = row * 3
                leaves[i + row] = (rotation[r] * x + rotation[r + 1] * y + rotation[r + 2] * z).toFloat()
            }
        }
    }

    private fun fit(cloud: SemanticPointCloud.Data, camera: FloatArray, walkable: IntArray): Ground? {
        val points = DoubleArray(((cloud.confidence.size + 16) / 17) * 3)
        var count = 0
        for (i in cloud.confidence.indices step 17) {
            if (cloud.confidence[i] < 0.55f || cloud.semanticRgb[i] !in walkable) continue
            val x = cloud.xyz[i * 3]
            val y = cloud.xyz[i * 3 + 1]
            val z = cloud.xyz[i * 3 + 2]
            if (z !in 0.5f..5f || y < -0.2f) continue
            for (row in 0..2) {
                val r = row * 4
                points[count * 3 + row] = (camera[r] * x + camera[r + 1] * y +
                    camera[r + 2] * z + camera[r + 3]).toDouble()
            }
            count++
        }
        if (count < 96) return null
        val random = Random(153)
        var best: Ground? = null
        var support = count * 3 / 5
        repeat(36) {
            val a = random.nextInt(count) * 3
            val b = random.nextInt(count) * 3
            val c = random.nextInt(count) * 3
            val dx = points[b] - points[a]
            val dy = points[b + 1] - points[a + 1]
            val dz = points[b + 2] - points[a + 2]
            val ex = points[c] - points[a]
            val ey = points[c + 1] - points[a + 1]
            val ez = points[c + 2] - points[a + 2]
            val nx = dy * ez - dz * ey
            val ny = dz * ex - dx * ez
            val nz = dx * ey - dy * ex
            val length = sqrt(nx * nx + ny * ny + nz * nz)
            if (length < 0.15 || abs(nz) < length * 0.72) return@repeat
            val signedLength = if (nz < 0) -length else length
            val x = nx / signedLength
            val y = ny / signedLength
            val z = nz / signedLength
            val offset = -(x * points[a] + y * points[a + 1] + z * points[a + 2])
            val cameraHeight = x * camera[3] + y * camera[7] + z * camera[11] + offset
            if (cameraHeight !in 0.6..2.4) return@repeat

            var inliers = 0
            var minX = Double.POSITIVE_INFINITY
            var maxX = Double.NEGATIVE_INFINITY
            var minY = Double.POSITIVE_INFINITY
            var maxY = Double.NEGATIVE_INFINITY
            for (k in 0 until count * 3 step 3) {
                if (abs(x * points[k] + y * points[k + 1] + z * points[k + 2] + offset) > 0.09) continue
                inliers++
                minX = minOf(minX, points[k])
                maxX = maxOf(maxX, points[k])
                minY = minOf(minY, points[k + 1])
                maxY = maxOf(maxY, points[k + 1])
            }
            if (inliers > support && maxX - minX >= 0.65 && maxY - minY >= 0.65) {
                support = inliers
                best = Ground(x, y, z, offset)
            }
        }
        return best
    }
}
