package com.elabrador.mobilenavigation

import android.content.Context
import android.os.SystemClock
import android.util.Log
import java.util.BitSet
import java.util.LongSummaryStatistics
import java.util.function.LongSupplier
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.sin

/** Owned by the semantic map worker. The optical origin is local to one glasses stream. */
internal class GlassesSemanticMap(private val context: Context, private val resolution: Float) {
    data class HeadingReference(val pose: GlassesPose, val trueHeading: Float)

    data class View(
        val evidence: FrameEvidence,
        val pose: GlassesPose?,
        val heading: Float,
        val routeBearing: Float,
        val navigationActive: Boolean,
        val headingReference: HeadingReference? = null,
        val phoneCamera: Boolean = false,
        val poseReceivedAt: Long = evidence.submittedElapsedMillis,
        val routeBearingAt: Long = evidence.submittedElapsedMillis,
        val routeRevision: Long = 0
    ) {
        // Preserve the original pose timestamp. An automatic reroute cannot refresh a stale pose.
        fun awaitingPhoneRoute(revision: Long): View {
            require(phoneCamera && navigationActive)
            return copy(routeRevision = revision, routeBearing = Float.NaN, routeBearingAt = -1L)
        }

        fun sameRoute(other: View) = evidence.generation == other.evidence.generation &&
            routeRevision == other.routeRevision && phoneCamera == other.phoneCamera

        fun hasFreshPose(now: Long): Boolean = pose != null &&
            if (phoneCamera) SemanticObservationPolicy.phoneSearchInputUsable(poseReceivedAt, now)
            else evidence.fresh(now)

        fun hasRouteTarget(now: Long): Boolean = routeBearing.isFinite() &&
            (!phoneCamera || SemanticObservationPolicy.phoneSearchInputUsable(routeBearingAt, now))
    }

    data class Projection(
        val result: LocalPlanner.PathResult,
        val capture: FrameEvidence,
        val view: View,
        val targetDegrees: Float,
        val displayGrid: Array<IntArray>? = null,
        val mapReadyAt: Long = capture.submittedElapsedMillis
    ) {
        fun mapUsable(now: Long): Boolean =
            if (view.phoneCamera) SemanticObservationPolicy.phoneMapUsable(mapReadyAt, now)
            else SemanticObservationPolicy.usable(capture, now)
    }

    private val planner = LocalPlanner(true)
    private var gravity = GlassesMapGravity()
    private var handle = 0L
    private var trackerGeneration: Long? = null
    private var routeGeneration: Long? = null
    private var routeRevision = 0L
    private var projectionTrackerGeneration: Long? = null
    private var headingOffset = Double.NaN
    private var capture: View? = null
    fun currentEvidence(): FrameEvidence? = capture?.evidence
    private var mapReadyAt = -1L
    private var leaves: FloatArray? = null
    private var insertedFrames = 0
    private var recordedPhoneCapture: FrameEvidence? = null
    private var recordedPhoneStartHard = false
    private var recordedPhoneFrontHard = BitSet()
    private var recordedPhoneGridAt = -1L

    // Owned by the single map executor. Send the projection to the UI before
    // serializing the native tree, without racing insertion or losing a frame.
    private var pendingSnapshot: FrameEvidence? = null

    fun finishPhoneSnapshot() {
        val evidence = pendingSnapshot ?: return
        pendingSnapshot = null
        NavigationRecording.safe { FullMapRecorder.record(handle, evidence) }
    }

    @JvmOverloads
    fun insert(view: View, cloud: SemanticPointCloud.Data, classColors: IntArray,
               groundFitPoints: FloatArray?, plane: SourceGroundConfidence.Plane? = null,
               deferSnapshot: Boolean = false): Boolean {
        // A waiting cloud and the current cloud may both arrive in one task.
        finishPhoneSnapshot()
        val pose = view.pose ?: return false
        if (cloud.confidence.isEmpty()) return false
        if (trackerGeneration != pose.generation) {
            // eLabrador inserts each timestamp-matched cloud into the existing tree.
            if (!view.phoneCamera) reset()
            trackerGeneration = pose.generation
        }
        if (handle == 0L) handle = NativeOctomap.nativeCreate(resolution)
        if (handle == 0L) return false
        val transform = cameraToWorld(pose)
        val walkable = SourceGroundConfidence.walkableColors(classColors)
        // Estimate vertical on original model confidence, before the floor boost.
        val gravitySample = if (view.phoneCamera || gravity.isAligned) null else
            SemanticPointCloud.Data(cloud.xyz, cloud.semanticRgb, cloud.confidence.clone())
        val worldForGround = if (view.phoneCamera) transform else gravity.alignPose(transform)
        val begin = SystemClock.elapsedRealtimeNanos()
        if (view.phoneCamera && plane != null) SourceGroundConfidence.applyPlane(cloud, worldForGround, walkable, plane, true)
        else if (view.phoneCamera) SourceGroundConfidence.applyPhone(cloud, worldForGround, walkable, groundFitPoints)
        else SourceGroundConfidence.apply(cloud, worldForGround, walkable, groundFitPoints)
        val weighted = SystemClock.elapsedRealtimeNanos()
        val inserted = NativeOctomap.nativeInsert(handle, cloud.xyz, cloud.semanticRgb, cloud.confidence, transform)
        if (inserted <= 0) return false
        val snapshot = NativeOctomap.nativeExportLeafs(handle) ?: return false
        val exported = SystemClock.elapsedRealtimeNanos()
        if (snapshot.isEmpty()) return false
        if (gravitySample != null && gravity.observe(gravitySample, transform, walkable)) {
            // The planner's retained path used the previous vertical axis.
            planner.clearTargetPath()
            if (headingOffset.isFinite()) {
                val originalYaw = rightAxisYaw(transform)
                val alignedYaw = rightAxisYaw(gravity.alignPose(transform))
                headingOffset += Math.toDegrees(alignedYaw - originalYaw)
            }
            Log.i("GlassesOctomap", "ground_aligned tracker=${pose.generation}")
        }
        if (!view.phoneCamera) gravity.alignLeaves(snapshot)
        capture = view
        leaves = snapshot
        mapReadyAt = -1L
        insertedFrames++
        if (view.phoneCamera && NavigationRecording.active(view.evidence.recordingSegment)) {
            NavigationRecording.safe {
                NavigationRecording.phoneCloud(cloud, pose, view.evidence, transform)
                val cloudRecorded = SystemClock.elapsedRealtimeNanos()
                NavigationRecording.phoneMap(snapshot, view.evidence, pose, transform)
                val localRecorded = SystemClock.elapsedRealtimeNanos()
                if (deferSnapshot) pendingSnapshot = view.evidence
                else FullMapRecorder.record(handle, view.evidence)
                NavigationRecording.cameraEvent(view.evidence.recordingSegment, "phone_map_insert_timing",
                    NavigationRecording.j("inference_id", view.evidence.inferenceId, "weight_ns", weighted - begin,
                        "octomap_ns", exported - weighted, "archive_ns", SystemClock.elapsedRealtimeNanos() - exported,
                        "cloud_record_ns", cloudRecorded - exported, "local_delta_ns", localRecorded - cloudRecorded,
                        "snapshot_deferred", deferSnapshot, "prefit", plane != null, "pose_generation", pose.generation))
            }
        }
        Log.i("GlassesOctomap", "frame=${view.evidence.cameraSeconds} tracker=${pose.generation}" +
            " fused_frames=$insertedFrames points=$inserted leaves=${snapshot.size / 8}")
        return true
    }

    @JvmOverloads
    fun project(view: View, clock: LongSupplier = LongSupplier(SystemClock::elapsedRealtime)): Projection? {
        val captured = capture ?: return null
        val measured = view.pose ?: return null
        val original = captured.pose ?: return null
        val now = clock.asLong
        if (!view.hasFreshPose(now)) return null
        if (view.phoneCamera) {
            if (mapReadyAt >= 0 && !SemanticObservationPolicy.phoneMapUsable(mapReadyAt, now)) return null
        } else if (original.generation != measured.generation ||
            !SemanticObservationPolicy.usable(captured.evidence, now)) return null
        val voxels = leaves ?: return null
        if (routeGeneration != view.evidence.generation || routeRevision != view.routeRevision ||
            projectionTrackerGeneration != measured.generation) {
            routeRevision = view.routeRevision
            planner.clearTargetPath()
            routeGeneration = view.evidence.generation
            projectionTrackerGeneration = measured.generation
            headingOffset = Double.NaN
        }
        val from = projectionPose(original, view.phoneCamera)
        val to = projectionPose(measured, view.phoneCamera)
        val yaw = rightAxisYaw(to)
        if (!headingOffset.isFinite() || view.phoneCamera) {
            val reference = view.headingReference?.takeIf { it.pose.generation == measured.generation }
            headingOffset = if (reference != null) {
                val referencePose = projectionPose(reference.pose, view.phoneCamera)
                reference.trueHeading + Math.toDegrees(rightAxisYaw(referencePose))
            } else if (view.phoneCamera) Double.NaN
            else view.heading + Math.toDegrees(yaw)
        }
        val target = DynamicHeadingCalibrator.normalizeDegrees(
            view.routeBearing - headingOffset + Math.toDegrees(yaw)).toFloat()
        val center = if (view.phoneCamera || original.generation != measured.generation) to else from
        val recordGrid = view.phoneCamera && captured.evidence.recordingSegment === view.evidence.recordingSegment &&
            NavigationRecording.active(captured.evidence.recordingSegment)
        val grid = MapTransform.octree2localprmapSource(context, voxels, center[3], center[7], center[11],
            to[3], to[7], yaw.toFloat(), view.phoneCamera, recordGrid)
        val display = rows(grid.displayCost)
        if (view.phoneCamera && mapReadyAt < 0) mapReadyAt = clock.asLong
        val result = when {
            !view.navigationActive -> LocalPlanner.PathResult.waitingWithGrid("等待开始导航", display)
            !view.hasRouteTarget(now) ->
                LocalPlanner.PathResult.waitingWithGrid("等待导航目标方向", display)
            !target.isFinite() -> LocalPlanner.PathResult.waitingWithGrid(
                if (view.phoneCamera) "等待手机后摄方向对齐" else "等待路线方向与眼镜朝向对齐", display)
            view.phoneCamera && original.generation != measured.generation ->
                LocalPlanner.PathResult.waitingWithGrid("等待新位姿入图", display)
            grid.known == 0 -> LocalPlanner.PathResult.waitingWithGrid("等待有效 OctoMap 局部代价图", display)
            else -> {
                val radians = Math.toRadians(target.toDouble())
                val searches = if (recordGrid) LongSummaryStatistics() else null
                val started = SystemClock.elapsedRealtimeNanos()
                val origin = if (view.phoneCamera) MapTransform.PHONE_ORIGIN else -7.9f
                val plan = planner.plan(rows(grid.cost), MapTransform.RESOLUTION, origin, origin, 0f, 0f,
                    sin(radians).toFloat(), cos(radians).toFloat(),
                    plannerPose(to, yaw, view.evidence.cameraSeconds), display, null, searches)
                val duration = SystemClock.elapsedRealtimeNanos() - started
                if (searches != null) NavigationRecording.safe {
                    NavigationRecording.cameraEvent(captured.evidence.recordingSegment, "phone_planner_timing",
                        NavigationRecording.j("evidence", NavigationRecording.evidence(captured.evidence),
                            "projection_elapsed_ms", view.evidence.captureElapsedMillis, "route_revision", view.routeRevision,
                            "local_planner_ns", duration, "astar_searches", searches.count,
                            "astar_ns", searches.sum, "success", plan.success, "blocked", plan.blocked))
                }
                plan
            }
        }
        if (recordGrid) {
            val center = (MapTransform.HEIGHT / 2) * MapTransform.WIDTH + MapTransform.WIDTH / 2
            val startHard = Env.isObstacleCost(grid.cost[center])
            val frontHard = nearObstacles(grid.displayCost)
            if (recordedPhoneCapture !== captured.evidence || recordedPhoneStartHard != startHard ||
                (recordedPhoneFrontHard != frontHard && now - recordedPhoneGridAt >= 250L) ||
                now - recordedPhoneGridAt >= 500L) {
                NavigationRecording.safe {
                    NavigationRecording.phoneGrid(grid, captured.evidence, view.evidence, to,
                        measured.generation, result.startCost)
                }
                recordedPhoneCapture = captured.evidence
                recordedPhoneStartHard = startHard
                recordedPhoneFrontHard = frontHard
                recordedPhoneGridAt = now
            }
        }
        Log.i("GlassesOctomap", "project_capture=${captured.evidence.cameraSeconds}" +
            " project_pose=${view.evidence.cameraSeconds} fused_frames=$insertedFrames known=${grid.known} measured_display=${grid.displayCost.count { it >= 0 }}" +
            " measured=${grid.measuredCells} observed_forward_m=${grid.observedForwardMeters} yaw_delta_deg=${Math.toDegrees(yaw - rightAxisYaw(from))}" +
            " active=${view.navigationActive} planned=${result.planned} success=${result.success}" +
            " target_deg=$target steering_deg=${result.steeringDegrees} blocked=${result.blocked}" +
            " waiting=${result.waitingReason.orEmpty()}")
        return Projection(result, captured.evidence, view, target, display, mapReadyAt)
    }

    fun reset() {
        finishPhoneSnapshot()
        if (handle != 0L) NativeOctomap.nativeClear(handle)
        trackerGeneration = null
        gravity = GlassesMapGravity()
        routeGeneration = null
        projectionTrackerGeneration = null
        headingOffset = Double.NaN
        capture = null
        mapReadyAt = -1L
        leaves = null
        insertedFrames = 0
        recordedPhoneCapture = null
        recordedPhoneStartHard = false
        recordedPhoneFrontHard.clear()
        recordedPhoneGridAt = -1L
        planner.clearTargetPath()
    }

    fun close() {
        finishPhoneSnapshot()
        if (handle != 0L) NativeOctomap.nativeDestroy(handle)
        handle = 0L
    }

    private fun rows(grid: IntArray) = Array(MapTransform.HEIGHT) {
        grid.copyOfRange(it * MapTransform.WIDTH, (it + 1) * MapTransform.WIDTH)
    }

    private fun nearObstacles(display: IntArray): BitSet {
        val centerRow = MapTransform.HEIGHT / 2
        val centerColumn = MapTransform.WIDTH / 2
        val hard = BitSet(15 * 9)
        for (row in centerRow..centerRow + 14) {
            for (column in centerColumn - 4..centerColumn + 4) {
                if (Env.isObstacleCost(display[row * MapTransform.WIDTH + column])) {
                    hard.set((row - centerRow) * 9 + column - centerColumn + 4)
                }
            }
        }
        return hard
    }

    private fun projectionPose(pose: GlassesPose, phoneCamera: Boolean): FloatArray {
        val transform = cameraToWorld(pose)
        return if (phoneCamera) transform else gravity.alignPose(transform)
    }

    // LocalPlanner reads the planar position and right-axis yaw of this pose.
    private fun plannerPose(matrix: FloatArray, yaw: Double, timestamp: Double): VinsMono.Pose {
        val value = DoubleArray(12)
        value[0] = matrix[3].toDouble()
        value[1] = matrix[7].toDouble()
        value[2] = matrix[11].toDouble()
        value[6] = 1.0
        value[10] = 1.0
        value[11] = timestamp
        val c = cos(yaw)
        val s = sin(yaw)
        return VinsMono.Pose(value, doubleArrayOf(c, -s, 0.0, s, c, 0.0, 0.0, 0.0, 1.0),
            DoubleArray(3))
    }

    companion object {
        // OpenCV's right/down/forward becomes the map's right/forward/up.
        internal fun cameraToWorld(pose: GlassesPose): FloatArray {
            val r = pose.rotation
            val p = pose.position
            return floatArrayOf(
                r[0].toFloat(), r[1].toFloat(), r[2].toFloat(), p[0].toFloat(),
                r[6].toFloat(), r[7].toFloat(), r[8].toFloat(), p[2].toFloat(),
                -r[3].toFloat(), -r[4].toFloat(), -r[5].toFloat(), -p[1].toFloat(),
                0f, 0f, 0f, 1f
            )
        }

        private fun rightAxisYaw(matrix: FloatArray): Double =
            atan2(matrix[4].toDouble(), matrix[0].toDouble())

        internal fun headingsAgree(previous: HeadingReference, current: HeadingReference): Boolean {
            if (previous.pose.generation != current.pose.generation) return false
            val previousYaw = Math.toDegrees(rightAxisYaw(cameraToWorld(previous.pose)))
            val currentYaw = Math.toDegrees(rightAxisYaw(cameraToWorld(current.pose)))
            val correctionChange = current.trueHeading + currentYaw - previous.trueHeading - previousYaw
            return abs(DynamicHeadingCalibrator.normalizeDegrees(correctionChange)) <= 6.0
        }

        internal fun nearby(a: View, b: View): Boolean {
            val old = a.pose ?: return false
            val current = b.pose ?: return false
            if (!a.sameRoute(b) || old.generation != current.generation) return false
            val headingChange = rightAxisYaw(cameraToWorld(current)) - rightAxisYaw(cameraToWorld(old))
            return hypot(old.position[0] - current.position[0], old.position[2] - current.position[2]) <
                MapTransform.RESOLUTION && abs(DynamicHeadingCalibrator.normalizeDegrees(
                    Math.toDegrees(headingChange))) <= 10.0
        }
    }
}
