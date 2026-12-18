package com.seaway.guideassistant.depth

import com.elabrador.mobilenavigation.GlassesCamera
import com.elabrador.mobilenavigation.MonocularDepth
import kotlin.math.floor

/** Projects the current depth observation into camera-relative X/Z cells. */
internal object GlassesDepthProjection {
    const val MAX_AGE_MS = 1_500L
    private const val PREVIEW_RETENTION_MS = 3_000L
    private const val GLASSES_CELL_METERS = 0.10f
    private const val PHONE_CELL_METERS = 0.15f
    private const val FORWARD_CELLS = 40
    private const val GRID_SIZE = FORWARD_CELLS * 2
    private const val UNKNOWN = -1
    private const val OBSERVED = 85
    private const val MIN_SAMPLES = 3
    private const val SAMPLE_STEP = 4

    enum class PreviewState { LIVE, UPDATING, WAITING }

    fun previewState(lastProjectionAt: Long, now: Long, latestFrameProjected: Boolean): PreviewState {
        if (lastProjectionAt < 0 || now - lastProjectionAt !in 0 until PREVIEW_RETENTION_MS) {
            return PreviewState.WAITING
        }
        return if (latestFrameProjected && now - lastProjectionAt < MAX_AGE_MS) PreviewState.LIVE
        else PreviewState.UPDATING
    }

    fun project(depth: FloatArray, inputFocalPx: Float, centerX: Float = Float.NaN): Array<IntArray>? {
        val width = MonocularDepth.WIDTH
        val height = MonocularDepth.HEIGHT
        if (depth.size != width * height || !inputFocalPx.isFinite() || inputFocalPx <= 0f) return null
        val phoneCamera = centerX.isFinite()
        val cellMeters = if (phoneCamera) PHONE_CELL_METERS else GLASSES_CELL_METERS

        val counts = IntArray(GRID_SIZE * FORWARD_CELLS)
        for (row in height * 35 / 100 until height * 82 / 100 step SAMPLE_STEP) {
            for (column in SAMPLE_STEP until width - SAMPLE_STEP step SAMPLE_STEP) {
                val z = depth[row * width + column]
                if (!z.isFinite() || z < 0.25f || z >= FORWARD_CELLS * cellMeters) continue
                val ray = if (phoneCamera) (column - centerX) / inputFocalPx.toDouble()
                else GlassesCamera.horizontalRay(column, row, inputFocalPx)
                val x = ray * z
                val gridColumn = FORWARD_CELLS + floor(x / cellMeters).toInt()
                if (gridColumn !in 0 until GRID_SIZE) continue
                val gridRow = (z / cellMeters).toInt().coerceAtMost(FORWARD_CELLS - 1)
                counts[gridRow * GRID_SIZE + gridColumn]++
            }
        }
        if (counts.none { it >= MIN_SAMPLES }) return null
        return Array(GRID_SIZE) { row ->
            IntArray(GRID_SIZE) { column ->
                val forward = row - FORWARD_CELLS
                if (forward >= 0 && counts[forward * GRID_SIZE + column] >= MIN_SAMPLES) OBSERVED else UNKNOWN
            }
        }
    }
}
