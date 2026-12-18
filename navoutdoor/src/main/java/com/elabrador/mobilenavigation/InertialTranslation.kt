package com.elabrador.mobilenavigation

import kotlin.random.Random

/** Fits translation from image observations after applying the capture-time IMU rotation. */
internal object InertialTranslation {
    data class Match(val x: Double, val y: Double, val z: Double, val rayX: Double, val rayY: Double) {
        val rhsX = rayX * z - x
        val rhsY = rayY * z - y
    }

    data class Fit(val x: Double, val y: Double, val z: Double, val inliers: IntArray)

    fun fit(matches: Array<Match>, fx: Double, fy: Double, minimum: Int): Fit? {
        val required = maxOf(minimum, (matches.size + 1) / 2)
        if (matches.size < required) return null
        val random = Random(843)
        var best = IntArray(0)
        repeat(48) {
            val first = random.nextInt(matches.size)
            val second = random.nextInt(matches.size)
            if (first == second) return@repeat
            val estimate = solve(matches, intArrayOf(first, second)) ?: return@repeat
            val inliers = support(matches, estimate, fx, fy)
            if (inliers.size > best.size) best = inliers
        }
        if (best.size < required) return null
        val refined = solve(matches, best) ?: return null
        val inliers = support(matches, refined, fx, fy)
        return refined.copy(inliers = inliers).takeIf { inliers.size >= required }
    }

    private fun solve(matches: Array<Match>, indices: IntArray): Fit? {
        var rayX = 0.0
        var rayY = 0.0
        var rhsX = 0.0
        var rhsY = 0.0
        for (index in indices) {
            val match = matches[index]
            rayX += match.rayX
            rayY += match.rayY
            rhsX += match.rhsX
            rhsY += match.rhsY
        }
        rayX /= indices.size
        rayY /= indices.size
        rhsX /= indices.size
        rhsY /= indices.size
        var spread = 0.0
        var covariance = 0.0
        for (index in indices) {
            val match = matches[index]
            val dx = match.rayX - rayX
            val dy = match.rayY - rayY
            spread += dx * dx + dy * dy
            covariance += dx * (match.rhsX - rhsX) + dy * (match.rhsY - rhsY)
        }
        if (spread < 0.004) return null
        val z = -covariance / spread
        return Fit(rhsX + rayX * z, rhsY + rayY * z, z, indices)
    }

    private fun support(matches: Array<Match>, fit: Fit, fx: Double, fy: Double): IntArray {
        val inliers = IntArray(matches.size)
        var count = 0
        for (i in matches.indices) {
            val match = matches[i]
            val z = match.z + fit.z
            if (z <= 0.15) continue
            val dx = fx * ((match.x + fit.x) / z - match.rayX)
            val dy = fy * ((match.y + fit.y) / z - match.rayY)
            if (dx * dx + dy * dy <= 9.0) inliers[count++] = i
        }
        return inliers.copyOf(count)
    }
}
