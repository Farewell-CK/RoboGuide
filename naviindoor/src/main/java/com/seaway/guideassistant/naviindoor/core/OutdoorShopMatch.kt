package com.seaway.guideassistant.naviindoor.core

import java.security.MessageDigest
import java.util.Locale

/** Identify the selected branch using its AMap address and GCJ-02 coordinates. */
data class OutdoorShopTarget(val name: String, val address: String, val latitude: Double, val longitude: Double) {
    init {
        require(name.isNotBlank())
        require(latitude.isFinite() && latitude in -90.0..90.0)
        require(longitude.isFinite() && longitude in -180.0..180.0)
    }

    fun storageKey(accountId: String, database: String): String {
        val identity = listOf(accountId, database.trimEnd('/'), name.trim(), address.trim(),
            String.format(Locale.ROOT, "%.5f,%.5f", latitude, longitude)).joinToString("\n")
        return MessageDigest.getInstance("SHA-256").digest(identity.toByteArray())
            .joinToString("") { "%02x".format(it.toInt() and 255) }
    }
}

data class OutdoorShopMatch(val score: Double?, val consecutive: Int, val matched: Boolean)

/** Experimental storefront threshold. Calibrate with real storefront images before deployment. */
class OutdoorShopMatcher(references: List<List<Double>>) {
    companion object {
        const val REQUIRED_REFERENCES = 3
        const val MAX_REFERENCES = 8
        const val REQUIRED_MATCHES = 2
        const val MAX_GAP_MS = 20_000L
    }

    private val valid = references.filter(::usableEmbedding)
    private var consecutive = 0
    private var lastAt = -1L

    fun reset() {
        consecutive = 0
        lastAt = -1L
    }

    fun observe(vector: List<Double>, capturedAtMs: Long): OutdoorShopMatch {
        if (valid.size < REQUIRED_REFERENCES || !usableEmbedding(vector)) {
            reset()
            return OutdoorShopMatch(null, 0, false)
        }
        val score = valid.maxOf { cosine(vector, it) }
        if (!score.isFinite() || score < 0.70) {
            reset()
            return OutdoorShopMatch(score.takeIf(Double::isFinite), 0, false)
        }
        if (lastAt >= 0 && capturedAtMs <= lastAt) return OutdoorShopMatch(score, consecutive, false)
        if (lastAt < 0 || capturedAtMs - lastAt > MAX_GAP_MS) consecutive = 0
        lastAt = capturedAtMs
        consecutive = (consecutive + 1).coerceAtMost(REQUIRED_MATCHES)
        return OutdoorShopMatch(score, consecutive, consecutive >= REQUIRED_MATCHES)
    }
}
