package com.elabrador.mobilenavigation

/** Publishes local navigation cues and the standalone depth preview. */
internal class GlassesNavigationGuidance(
    private val stopMeters: Float,
    private val warningMeters: Float
) {
    data class Cue(
        val text: String,
        val level: GuidanceLevel,
        val stopDepth: GlassesObstacleGuidance.Observation? = null
    )

    companion object {
        const val PHONE_STOP_RELEASE_MARGIN_METERS = 0.20f
    }

    private val stabilizer = GuidanceStabilizer()
    private val tracker = NavigationCue.Tracker()
    private val composer = GuidanceTextComposer()
    private var view: GlassesSemanticMap.View? = null
    private var projection: GlassesSemanticMap.Projection? = null
    private var lastMeasuredGrid: Array<IntArray>? = null
    private var depthAt = -1L
    var observation: GlassesObstacleGuidance.Observation? = null
        private set

    var sourceLabel = "眼镜"
    var phoneCamera = false
        set(active) {
            if (field != active) {
                phoneStopDepth = null
                firstClearPhoneDepthAt = null
            }
            field = active
        }
    private var viewDirection = Float.NaN
    private var viewAttitude: FloatArray? = null
    private var phoneStopDepth: GlassesObstacleGuidance.Observation? = null
    private var firstClearPhoneDepthAt: Long? = null

    fun observeViewDirection(direction: Float, cameraToInertial: FloatArray? = null) {
        viewDirection = direction
        viewAttitude = cameraToInertial
    }

    private var stopped = false
    private var stopText = "停止"

    val currentView: GlassesSemanticMap.View? get() = view

    fun observe(next: GlassesSemanticMap.View, depth: GlassesObstacleGuidance.Observation?) {
        observeView(next)
        observeDepth(next.evidence.captureElapsedMillis, depth)
    }

    fun observeView(next: GlassesSemanticMap.View) {
        view = next
    }

    fun observeDepth(capturedAt: Long, depth: GlassesObstacleGuidance.Observation?) {
        if (capturedAt <= depthAt) return
        depthAt = capturedAt
        observation = depth
    }

    fun accept(result: GlassesSemanticMap.Projection, now: Long): Boolean {
        val latest = view ?: return false
        if (!usable(result, latest, now)) return false
        val measured = result.displayGrid?.any { row -> row.any { it >= 0 } }
        if (measured == true) lastMeasuredGrid = result.displayGrid
        projection = if (result.view.phoneCamera && measured == false) {
            result.copy(result = LocalPlanner.PathResult.waiting("等待有效近场观测"))
        } else result
        return true
    }

    fun visibleResult(result: GlassesSemanticMap.Projection): LocalPlanner.PathResult {
        val grid = lastMeasuredGrid ?: return result.result
        if (!result.view.phoneCamera || result.displayGrid == null || result.displayGrid === grid) return result.result
        return LocalPlanner.PathResult.waitingWithGrid("保留上一张局部地图，等待有效近场观测", grid)
    }

    fun clearView(): Boolean {
        val hadPlan = projection != null
        view = null
        depthAt = -1L
        viewDirection = Float.NaN
        viewAttitude = null
        observation = null
        firstClearPhoneDepthAt = null
        projection = null
        lastMeasuredGrid = null
        return hadPlan
    }

    fun reset(keepPhoneDepthStop: Boolean = false) {
        clearView()
        if (!keepPhoneDepthStop) phoneStopDepth = null
        stabilizer.reset()
        tracker.reset()
        composer.reset()
        stopped = false
        stopText = "停止"
    }

    private fun currentDepth(): GlassesObstacleGuidance.Observation? =
        observation.takeIf { !phoneCamera || GlassesObstacleGuidance.matchesView(it, viewDirection, viewAttitude) }

    fun depthInCurrentView() = currentDepth() != null

    fun previewCue(now: Long): GlassesObstacleGuidance.Cue =
        GlassesObstacleGuidance.evaluate(currentDepth(), now, stopMeters, warningMeters)

    private fun phoneDepthStop(now: Long): GlassesObstacleGuidance.Observation? {
        val depth = currentDepth()
        when {
            depth == null || GlassesObstacleGuidance.unavailableReason(depth, now) != null ->
                firstClearPhoneDepthAt = null
            depth.front <= stopMeters -> {
                phoneStopDepth = depth
                firstClearPhoneDepthAt = null
            }
            phoneStopDepth != null -> {
                val firstClearAt = firstClearPhoneDepthAt
                when {
                    depth.front < stopMeters + PHONE_STOP_RELEASE_MARGIN_METERS ->
                        firstClearPhoneDepthAt = null
                    firstClearAt == null || depth.capturedAt - firstClearAt >= GlassesObstacleGuidance.MAX_AGE_MILLIS ->
                        firstClearPhoneDepthAt = depth.capturedAt
                    depth.capturedAt > firstClearAt -> {
                        phoneStopDepth = null
                        firstClearPhoneDepthAt = null
                    }
                }
            }
        }
        return phoneStopDepth
    }

    fun retainedMap(now: Long): LocalPlanner.PathResult? {
        val current = view ?: return null
        val last = projection ?: return null
        val grid = lastMeasuredGrid ?: return null
        if (current.evidence.generation != last.view.evidence.generation) return null
        val targetExpired = current.phoneCamera && last.result.planned && !current.hasRouteTarget(now)
        if (usable(last, current, now) && !targetExpired) return null
        val reason = when {
            !current.hasFreshPose(now) -> "已保留局部地图，正在恢复${sourceLabel}定位"
            targetExpired -> "已保留局部地图，等待导航目标方向"
            current.phoneCamera && current.pose?.generation != last.view.pose?.generation ->
                "已保留局部地图，等待更新路线"
            current.pose?.generation != last.view.pose?.generation ||
                !last.mapUsable(now) -> "已保留局部地图，正在重建当前视野地图"
            current.phoneCamera && !GlassesSemanticMap.nearby(last.view, current) -> "正在按当前镜头位置更新局部路线"
            current.phoneCamera -> "已保留局部地图，正在刷新当前位姿"
            else -> return null
        }
        return LocalPlanner.PathResult.waitingWithGrid(reason, grid)
    }

    fun update(now: Long, routeBearing: Float, headingAlignmentNeeded: Boolean = false): Cue {
        if (phoneCamera) {
            phoneDepthStop(now)?.let { depth ->
                tracker.reset()
                composer.reset()
                val stop = GlassesObstacleGuidance.Cue.STOP
                return Cue(stop.text, stop.level, depth)
            }
        }
        val latest = view
        val result = projection?.takeIf { latest != null && usable(it, latest, now) &&
            routeBearingMatches(it.view.routeBearing, routeBearing) }?.result
        if (phoneCamera) {
            // The upstream pose callback follows a valid path with at least two points.
            if (latest?.hasRouteTarget(now) != true || result?.planned != true ||
                !result.success || result.blocked || result.worldPath.size < 2 || headingAlignmentNeeded) {
                tracker.reset()
                composer.reset()
                return Cue("", GuidanceLevel.MUTED)
            }
            val direction = tracker.update(true, true, false, result.steeringDegrees)
            val spoken = if (direction.isNotEmpty() && kotlin.math.abs(result.steeringDegrees) >= 65f) {
                "原地$direction"
            } else direction
            val level = when (direction) {
                "" -> GuidanceLevel.MUTED
                "直走" -> GuidanceLevel.SAFE
                else -> GuidanceLevel.WARNING
            }
            return Cue(composer.update(spoken, VisionHintSnapshot.EMPTY, now), level)
        }

        val depths = currentDepth()
        val obstacle = GlassesObstacleGuidance.evaluate(depths, now, stopMeters, warningMeters)
        val steering = result?.steeringDegrees ?: 0f
        val side = if (steering > 0f) depths?.left else depths?.right
        val blockedSide = steering != 0f && side != null && side in 0.25f..stopMeters
        val routeCue = if (result?.planned == true) tracker.update(true, result.success, result.blocked, steering)
            else "停止"
        val next = when {
            obstacle == GlassesObstacleGuidance.Cue.STOP || blockedSide || headingAlignmentNeeded -> "停止"
            obstacle == GlassesObstacleGuidance.Cue.UNAVAILABLE -> "停止"
            else -> routeCue
        }
        val obstructed = obstacle == GlassesObstacleGuidance.Cue.FRONT
        val requested = if (obstructed && next == "直走") "停止" else next
        var stable = stabilizer.updateValidated(requested, true, now, latest?.evidence)
        if (obstructed && stable != "停止" && stable != requested) {
            stable = stabilizer.updateValidated("停止", true, now, latest?.evidence)
        }
        if (stable == "停止") {
            stopText = when {
                obstacle == GlassesObstacleGuidance.Cue.STOP -> obstacle.text
                obstacle == GlassesObstacleGuidance.Cue.UNAVAILABLE -> obstacle.text.replace("眼镜", sourceLabel)
                latest?.pose == null || !latest.evidence.fresh(now) -> "请停下，正在恢复${sourceLabel}定位"
                headingAlignmentNeeded -> "请停下，等待${sourceLabel}方向重新标定"
                !stopped || stopText != GlassesObstacleGuidance.Cue.STOP.text -> "停止"
                else -> stopText
            }
            stopped = true
            return Cue(stopText, GuidanceLevel.DANGER)
        }
        stopped = false
        return Cue(composer.update(stable, VisionHintSnapshot.EMPTY, now),
            if (stable == "直走") GuidanceLevel.SAFE else GuidanceLevel.WARNING)
    }

    private fun routeBearingMatches(planned: Float, actual: Float): Boolean {
        if (!phoneCamera) return planned.compareTo(actual) == 0
        if (!planned.isFinite() || !actual.isFinite()) return false
        val change = DynamicHeadingCalibrator.normalizeDegrees((actual - planned).toDouble())
        return kotlin.math.abs(change) <= 5.0
    }

    private fun usable(result: GlassesSemanticMap.Projection, latest: GlassesSemanticMap.View, now: Long) =
        latest.hasFreshPose(now) && result.view.hasFreshPose(now) &&
            latest.navigationActive == result.view.navigationActive &&
            GlassesSemanticMap.nearby(result.view, latest) &&
            result.mapUsable(now)
}
